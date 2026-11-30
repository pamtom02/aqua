"""HTTP boundary limits independent of route and domain implementations."""

import asyncio
import time
from uuid import UUID, uuid4

from starlette.datastructures import Headers
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.config import settings
from app.observability import correlation_context, event, install_safe_logs


class HttpSecurityMiddleware:
    def __init__(self, app):
        self.app = app
        install_safe_logs()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        try:
            correlation_id = str(UUID(headers.get("x-correlation-id", "")))
        except (ValueError, TypeError, AttributeError):
            correlation_id = str(uuid4())
        scope.setdefault("state", {})["correlation_id"] = correlation_id
        context_token = correlation_context.set(correlation_id)
        started = time.monotonic()
        response_started = False
        response_finished = False
        response_status = 500
        origin = headers.get("origin")
        limit = (
            101 * 1024 * 1024
            if headers.get("content-type", "").startswith("multipart/form-data")
            else 2 * 1024 * 1024
        )
        status, detail = None, None
        if headers.get("content-encoding", "identity").lower() != "identity":
            status, detail = 415, "La compresión de solicitudes no está admitida."
        elif (
            scope["method"] in {"POST", "PUT", "PATCH", "DELETE"}
            and origin
            and origin not in settings.cors_origins_list
        ):
            status, detail = 403, "Origen no permitido."
        if headers.get("content-length") is not None:
            try:
                length = int(headers["content-length"])
                if length < 0:
                    status, detail = 400, "Tamaño de solicitud no válido."
                elif length > limit:
                    status, detail = 413, "La solicitud supera el tamaño permitido."
            except ValueError:
                status, detail = 400, "Tamaño de solicitud no válido."

        async def secured_send(message):
            nonlocal response_started, response_finished, response_status
            if message["type"] == "http.response.start":
                response_started = True
                response_status = message["status"]
                response_headers = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower() != b"x-correlation-id"
                ]
                response_headers.append(
                    (b"x-correlation-id", correlation_id.encode("ascii"))
                )
                if scope["path"].startswith(("/api/v1/library", "/api/v1/reports")):
                    response_headers.append((b"cache-control", b"no-store"))
                response_headers.extend(
                    [
                        (b"x-content-type-options", b"nosniff"),
                        (b"x-frame-options", b"DENY"),
                        (b"referrer-policy", b"no-referrer"),
                        (
                            b"permissions-policy",
                            b"camera=(), microphone=(), geolocation=()",
                        ),
                    ]
                )
                if scope["path"] not in {"/docs", "/redoc", "/docs/oauth2-redirect"}:
                    response_headers.append(
                        (
                            b"content-security-policy",
                            b"default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
                        )
                    )
                if settings.environment == "production":
                    # This host only; do not opt unrelated university subdomains in.
                    response_headers.append(
                        (b"strict-transport-security", b"max-age=31536000")
                    )
                message = {**message, "headers": response_headers}
            elif message["type"] == "http.response.body" and not message.get(
                "more_body", False
            ):
                response_finished = True
            await send(message)

        if status:
            try:
                return await JSONResponse(
                    {"message": detail, "correlation_id": correlation_id},
                    status_code=status,
                )(scope, receive, secured_send)
            finally:
                correlation_context.reset(context_token)
        if settings.environment == "production" and headers.get(
            "content-type", ""
        ).startswith("multipart/form-data"):
            # FastAPI parses multipart before route dependencies. Authenticate at
            # this outer boundary so unauthenticated uploads never reach parsing.
            from app.auth import AuthException, verify_session
            from app.dependencies import require_internal_service
            from fastapi.security import HTTPAuthorizationCredentials

            try:
                if scope["path"].startswith("/api/v1/executions/") and scope[
                    "path"
                ].endswith("/artifact"):
                    require_internal_service(headers.get("x-internal-token"))
                else:
                    scheme, _, token = headers.get("authorization", "").partition(" ")
                    if scheme.lower() != "bearer" or not token:
                        raise HTTPException(
                            401, "Autenticación requerida antes de cargar archivos."
                        )
                    await run_in_threadpool(
                        verify_session,
                        HTTPAuthorizationCredentials(
                            scheme="Bearer", credentials=token
                        ),
                        Request(scope),
                    )
            except (HTTPException, AuthException) as exc:
                error_status = (
                    exc.status_code if isinstance(exc, HTTPException) else 401
                )
                try:
                    return await JSONResponse(
                        {
                            "message": "Carga no autorizada.",
                            "correlation_id": correlation_id,
                        },
                        status_code=error_status,
                    )(scope, receive, secured_send)
                finally:
                    correlation_context.reset(context_token)
        received = 0

        async def limited_receive():
            nonlocal received
            try:
                message = await asyncio.wait_for(receive(), timeout=30)
            except TimeoutError:
                raise HTTPException(
                    408, "Se agotó el tiempo para recibir la solicitud."
                ) from None
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(413, "La solicitud supera el tamaño permitido.")
            return message

        try:
            await self.app(scope, limited_receive, secured_send)
        except Exception as error:
            event("unhandled_error", error_type=type(error).__name__)
            if not response_started:
                await JSONResponse(
                    {
                        "error": "InternalServerError",
                        "message": "Error interno del servicio.",
                        "correlation_id": correlation_id,
                    },
                    status_code=500,
                )(scope, receive, secured_send)
            elif not response_finished:
                await secured_send(
                    {"type": "http.response.body", "body": b"", "more_body": False}
                )
        finally:
            route = getattr(scope.get("route"), "path", "<unmatched>")
            event(
                "http_request",
                method=scope["method"],
                route=route,
                status=response_status,
                duration_ms=round((time.monotonic() - started) * 1000, 3),
            )
            correlation_context.reset(context_token)
