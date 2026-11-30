"""Core library HTTP routes. Every operation uses the server-validated identity."""

from datetime import datetime
from uuid import UUID, uuid4
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from app.auth import verify_access_token
from app.access_guards import request_budget, require_recent_mfa
from app.config import settings
from app.database import database
from app.library_schemas import (
    PublishInput,
    ResourceInput,
    ResourceReportInput,
    ResolveReportInput,
    ReviewDecision,
    RevisionInput,
    VersionEdit,
    VersionInput,
)
from application.library import LibraryService
from infrastructure.library import LibraryStore, public_value

router = APIRouter(prefix="/api/v1/library", tags=["Library"])

FORBIDDEN_EXAMPLE = {
    "error": "forbidden",
    "message": "No tienes permiso para esta operación.",
    "correlation_id": "55555555-5555-4555-8555-555555555555",
}
router.responses[403] = {
    "description": "Sesión válida sin permiso suficiente.",
    "content": {"application/json": {"example": FORBIDDEN_EXAMPLE}},
}


def actor(request: Request, user: dict = Depends(verify_access_token)):
    if not settings.library_enabled:
        raise HTTPException(503, "La biblioteca está deshabilitada.")
    if database is None:
        raise HTTPException(503, "Base de datos sin configurar.")
    identity = {"id": UUID(user["sub"]), "role": user.get("role", "")}
    sensitive = request.method == "DELETE" or request.url.path.endswith(
        ("/publish", "/decision", "/resolve")
    )
    if sensitive and settings.environment == "production":
        require_recent_mfa(user)
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        request_budget(request, identity["id"], "library")
    return identity


def service():
    return LibraryService(LibraryStore(database))


def correlation(request):
    return getattr(request.state, "correlation_id", None) or str(uuid4())


class FileOutput(BaseModel):
    filename: str
    content_type: str
    checksum: str
    size: int


class VersionOutput(VersionInput):
    model_config = ConfigDict(extra="ignore")
    id: UUID
    resource_id: UUID
    number: int
    revision: int
    status: Literal["draft", "in_review", "approved", "rejected", "published"]
    organization_id: UUID
    owner_id: UUID
    selected_version_id: UUID
    published_version_id: UUID | None
    is_official_dataset: bool
    attribution: str
    created_by: UUID
    created_at: datetime
    published_by: UUID | None
    published_at: datetime | None
    file: FileOutput | None


class ResourceListOutput(BaseModel):
    items: list[VersionOutput]
    total: int
    limit: int
    offset: int


class VersionListOutput(BaseModel):
    items: list[VersionOutput]


class ReviewOutput(BaseModel):
    id: UUID
    version_id: UUID
    version_revision: int
    requested_by: UUID
    requested_at: datetime
    status: Literal["pending", "approved", "rejected", "withdrawn"]
    decided_by: UUID | None
    decided_at: datetime | None
    reason: str | None


class ReviewListOutput(BaseModel):
    items: list[ReviewOutput]


VISIBLE_VERSION_EXAMPLE = {
    "id": "11111111-1111-4111-8111-111111111111",
    "resource_id": "22222222-2222-4222-8222-222222222222",
    "organization_id": "33333333-3333-4333-8333-333333333333",
    "owner_id": "44444444-4444-4444-8444-444444444444",
    "selected_version_id": "11111111-1111-4111-8111-111111111111",
    "published_version_id": "11111111-1111-4111-8111-111111111111",
    "number": 1,
    "revision": 2,
    "status": "published",
    "title": "Protocolo sintético para probar el contrato",
    "author": None,
    "resource_type": "protocol",
    "license": "CC0-1.0",
    "source_url": "https://example.invalid/reference",
    "lake_id": "66666666-6666-4666-8666-666666666666",
    "visibility": "organization",
    "description": "Ejemplo de contrato; no es un recurso ambiental real.",
    "is_official_dataset": False,
    "attribution": "Autor desconocido; CC0-1.0; versión 1; https://example.invalid/reference",
    "created_by": "44444444-4444-4444-8444-444444444444",
    "created_at": "2026-11-29T12:00:00Z",
    "published_by": "77777777-7777-4777-8777-777777777777",
    "published_at": "2026-11-29T12:05:00Z",
    "file": {
        "filename": "reference.md",
        "content_type": "text/plain; charset=utf-8",
        "checksum": "0" * 64,
        "size": 48,
    },
}
VersionOutput.model_config["json_schema_extra"] = {
    "examples": [
        VISIBLE_VERSION_EXAMPLE,
        {
            **VISIBLE_VERSION_EXAMPLE,
            "status": "in_review",
            "published_version_id": None,
            "published_by": None,
            "published_at": None,
        },
    ]
}


@router.post("/resources", status_code=201, response_model=VersionOutput)
def create_resource(body: ResourceInput, request: Request, user: dict = Depends(actor)):
    return service().create(user, body.model_dump(), correlation(request))


@router.get("/resources", response_model=ResourceListOutput)
def list_resources(
    lake_id: UUID | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=50000),
    user: dict = Depends(actor),
):
    return public_value(
        service().list(user, lake_id=lake_id, limit=limit, offset=offset)
    )


@router.get("/resources/{resource_id}", response_model=VersionOutput)
def get_resource(resource_id: UUID, user: dict = Depends(actor)):
    return service().detail(user, resource_id)


@router.get("/resources/{resource_id}/versions", response_model=VersionListOutput)
def list_versions(resource_id: UUID, user: dict = Depends(actor)):
    return public_value(service().versions(user, resource_id))


@router.post(
    "/resources/{resource_id}/versions", status_code=201, response_model=VersionOutput
)
def create_version(
    resource_id: UUID, body: VersionInput, request: Request, user: dict = Depends(actor)
):
    return service().new_version(
        user, resource_id, body.model_dump(), correlation(request)
    )


@router.get(
    "/resources/{resource_id}/versions/{version_id}", response_model=VersionOutput
)
def get_version(resource_id: UUID, version_id: UUID, user: dict = Depends(actor)):
    return service().detail(user, resource_id, version_id)


@router.patch(
    "/resources/{resource_id}/versions/{version_id}", response_model=VersionOutput
)
def edit_version(
    resource_id: UUID,
    version_id: UUID,
    body: VersionEdit,
    request: Request,
    user: dict = Depends(actor),
):
    return service().edit(
        user, resource_id, version_id, body.model_dump(), correlation(request)
    )


@router.put(
    "/resources/{resource_id}/versions/{version_id}/file", response_model=VersionOutput
)
async def upload_file(
    resource_id: UUID,
    version_id: UUID,
    request: Request,
    filename: str = Query(min_length=1, max_length=80),
    expected_revision: int = Query(ge=1),
    user: dict = Depends(actor),
):
    use_case = service()
    await run_in_threadpool(
        use_case.check_file_edit, user, resource_id, version_id, expected_revision
    )
    if request.headers.get("content-type", "").split(";")[0] not in {
        "application/octet-stream",
        "text/plain",
        "text/markdown",
    }:
        raise HTTPException(415, "Usa texto plano UTF-8 para el archivo de biblioteca.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 1048576:
            raise HTTPException(413, "El archivo supera 1 MiB.")
        body.extend(chunk)
    return await run_in_threadpool(
        use_case.upload,
        user,
        resource_id,
        version_id,
        expected_revision,
        filename,
        bytes(body),
        correlation(request),
    )


@router.get("/resources/{resource_id}/versions/{version_id}/file")
def download_file(resource_id: UUID, version_id: UUID, user: dict = Depends(actor)):
    file = service().download(user, resource_id, version_id)
    return Response(
        content=bytes(file["content"]),
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{file["filename"]}"',
            "X-Content-SHA256": file["checksum"],
            "Cache-Control": "no-store",
        },
    )


@router.delete("/resources/{resource_id}/versions/{version_id}/file", status_code=204)
def delete_draft_file(
    resource_id: UUID,
    version_id: UUID,
    request: Request,
    expected_revision: int = Query(ge=1),
    user: dict = Depends(actor),
):
    service().remove_file(
        user, resource_id, version_id, expected_revision, correlation(request)
    )
    return Response(status_code=204)


@router.post(
    "/resources/{resource_id}/versions/{version_id}/reviews",
    status_code=201,
    response_model=ReviewOutput,
)
def request_review(
    resource_id: UUID,
    version_id: UUID,
    body: RevisionInput,
    request: Request,
    user: dict = Depends(actor),
):
    return public_value(
        service().request_review(
            user, resource_id, version_id, body.expected_revision, correlation(request)
        )
    )


@router.get(
    "/resources/{resource_id}/versions/{version_id}/reviews",
    response_model=ReviewListOutput,
)
def list_reviews(resource_id: UUID, version_id: UUID, user: dict = Depends(actor)):
    return public_value(service().reviews(user, resource_id, version_id))


@router.post("/reviews/{review_id}/decision", response_model=ReviewOutput)
def decide_review(
    review_id: UUID, body: ReviewDecision, request: Request, user: dict = Depends(actor)
):
    return public_value(
        service().decide(user, review_id, body.model_dump(), correlation(request))
    )


@router.post(
    "/resources/{resource_id}/versions/{version_id}/withdraw",
    response_model=VersionOutput,
)
def withdraw_review(
    resource_id: UUID,
    version_id: UUID,
    body: RevisionInput,
    request: Request,
    user: dict = Depends(actor),
):
    return service().withdraw(
        user, resource_id, version_id, body.expected_revision, correlation(request)
    )


@router.post(
    "/resources/{resource_id}/versions/{version_id}/publish",
    response_model=VersionOutput,
)
def publish_version(
    resource_id: UUID,
    version_id: UUID,
    body: PublishInput,
    request: Request,
    user: dict = Depends(actor),
):
    return service().publish(
        user, resource_id, version_id, body.model_dump(), correlation(request)
    )


@router.get("/resources/{resource_id}/audit")
def list_audit(resource_id: UUID, user: dict = Depends(actor)):
    return public_value(service().audit(user, resource_id))


@router.post("/resources/{resource_id}/versions/{version_id}/reports", status_code=201)
def report_resource(
    resource_id: UUID,
    version_id: UUID,
    body: ResourceReportInput,
    request: Request,
    user: dict = Depends(actor),
):
    return public_value(
        service().report_resource(
            user, resource_id, version_id, body.reason, correlation(request)
        )
    )


@router.get("/resources/{resource_id}/reports")
def list_resource_reports(resource_id: UUID, user: dict = Depends(actor)):
    return public_value(service().reports(user, resource_id))


@router.post("/resource-reports/{report_id}/resolve")
def resolve_resource_report(
    report_id: UUID,
    body: ResolveReportInput,
    request: Request,
    user: dict = Depends(actor),
):
    return public_value(
        service().resolve_report(user, report_id, body.reason, correlation(request))
    )
