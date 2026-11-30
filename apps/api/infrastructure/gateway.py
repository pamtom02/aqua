from collections.abc import Mapping
from uuid import uuid4
import asyncio
import json

import httpx

HOP_BY_HOP_HEADERS = {
    "connection",
    "content-length",
    "host",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}
RESPONSE_HEADERS_TO_DROP = HOP_BY_HOP_HEADERS | {"content-encoding"}
SAFE_RESPONSE_HEADERS = {
    "content-type",
    "retry-after",
    "content-disposition",
    "x-content-sha256",
    "etag",
}


async def forward_request(
    method: str,
    incoming_headers: Mapping[str, str],
    body: bytes,
    query: str,
    service_url: str,
    path: str,
    timeout_seconds: float = 5.0,
    max_response_bytes: int = 2 * 1024 * 1024,
) -> tuple[int, bytes, dict[str, str]]:
    correlation_id = (
        incoming_headers.get("x-correlation-id")
        or incoming_headers.get("correlation_id")
        or str(uuid4())
    )
    headers = {
        name: value
        for name, value in incoming_headers.items()
        if name.lower()
        not in HOP_BY_HOP_HEADERS | {"x-correlation-id", "correlation_id"}
    }
    headers["X-Correlation-ID"] = correlation_id
    headers["Accept-Encoding"] = "identity"

    target_url = f"{service_url.rstrip('/')}/{path.lstrip('/')}"
    if query:
        target_url = f"{target_url}?{query}"

    def failure(status, code, message):
        return (
            status,
            json.dumps(
                {"error": code, "message": message, "correlation_id": correlation_id}
            ).encode(),
            {"content-type": "application/json", "X-Correlation-ID": correlation_id},
        )

    try:
        async with asyncio.timeout(timeout_seconds):
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(timeout_seconds, connect=min(timeout_seconds, 3)),
                follow_redirects=False,
                trust_env=False,
            ) as client:
                async with client.stream(
                    method, target_url, headers=headers, content=body
                ) as upstream:
                    if 300 <= upstream.status_code < 400:
                        return failure(
                            502,
                            "dependency_redirect",
                            "La dependencia devolvió una redirección no permitida.",
                        )
                    if upstream.status_code >= 400:
                        return failure(
                            upstream.status_code,
                            "dependency_error",
                            "La dependencia rechazó la solicitud.",
                        )
                    if (
                        upstream.headers.get("content-encoding", "identity").lower()
                        != "identity"
                    ):
                        return failure(
                            502,
                            "dependency_encoding",
                            "La dependencia devolvió una compresión no permitida.",
                        )
                    length = upstream.headers.get("content-length")
                    if length and (
                        not length.isdigit() or int(length) > max_response_bytes
                    ):
                        return failure(
                            502,
                            "dependency_response_limit",
                            "La respuesta de la dependencia supera el límite.",
                        )
                    data = bytearray()
                    async for chunk in upstream.aiter_bytes(65536):
                        if len(data) + len(chunk) > max_response_bytes:
                            return failure(
                                502,
                                "dependency_response_limit",
                                "La respuesta de la dependencia supera el límite.",
                            )
                        data.extend(chunk)
                    response_headers = {
                        name: value
                        for name, value in upstream.headers.items()
                        if name.lower() in SAFE_RESPONSE_HEADERS
                    }
                    response_headers["X-Correlation-ID"] = correlation_id
                    return upstream.status_code, bytes(data), response_headers
    except (TimeoutError, httpx.TimeoutException):
        return failure(
            504, "dependency_timeout", "La dependencia agotó el tiempo de respuesta."
        )
    except httpx.HTTPError:
        return failure(
            502, "dependency_unavailable", "La dependencia no está disponible."
        )
