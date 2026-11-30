"""Private pilot reports, safe Markdown export and downloadable reference index."""

import hashlib
import json
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.database import database
from app.config import settings
from app.library import actor, correlation
from app.library_schemas import InputModel
from application.pilot_reports import PilotReportService
from infrastructure.library import LibraryStore, public_value

router = APIRouter(prefix="/api/v1/reports", tags=["Pilot reports"])


class PilotReportInput(InputModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    organization_id: UUID
    estimate_id: UUID
    visibility: Literal["private", "organization"] = "private"
    title: str = Field(min_length=1, max_length=200)
    method: str = Field(min_length=1, max_length=8000)
    limitations: str = Field(min_length=1, max_length=8000)
    resource_version_ids: list[UUID] = Field(default_factory=list, max_length=10)
    expected_dataset_version: str | None = Field(
        default=None, min_length=1, max_length=100
    )

    @field_validator("resource_version_ids")
    @classmethod
    def unique_resources(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("No repitas una versión de recurso.")
        return values


class EvidenceReference(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str | None
    available: bool
    href: str | None


class ReportResource(BaseModel):
    id: UUID
    resource_id: UUID
    version: int
    license: str
    source_url: str
    attribution: str
    checksum: str | None
    href: str


class ReferenceMetrics(BaseModel):
    sample_count: int = Field(ge=2)
    mae: float = Field(ge=0, allow_inf_nan=False)
    rmse: float = Field(ge=0, allow_inf_nan=False)
    r2: float | None = Field(allow_inf_nan=False)
    unit: Literal["µg/L"]


class PilotReportPayload(BaseModel):
    schema_version: Literal["aquabloom-pilot-report-v1"] = Field(alias="schema")
    title: str
    method: str
    limitations: str
    content_format: Literal["plain_text"]
    experimental: Literal[True]
    warnings: list[str]
    references: dict[str, EvidenceReference]
    resources: list[ReportResource]
    quality: dict | None
    measurement: dict | None
    metrics: ReferenceMetrics | None
    metrics_scope: str
    missing_references: list[str]


class PilotReportOutput(BaseModel):
    id: UUID
    organization_id: UUID
    owner_id: UUID
    visibility: Literal["private", "organization"]
    title: str
    method: str
    limitations: str
    estimate_id: UUID
    payload: PilotReportPayload
    created_at: datetime


class ReferenceIndex(BaseModel):
    report_id: UUID
    estimate_id: UUID
    references: dict[str, EvidenceReference]
    resources: list[ReportResource]
    missing_references: list[str]


def service():
    return PilotReportService(LibraryStore(database))


@router.post("", status_code=201, response_model=PilotReportOutput)
def create_report(
    body: PilotReportInput, request: Request, user: dict = Depends(actor)
):
    return public_value(service().create(user, body.model_dump(), correlation(request)))


@router.get("")
def list_reports(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=50000),
    user: dict = Depends(actor),
):
    return public_value(service().list(user, limit, offset))


@router.get("/{report_id}", response_model=PilotReportOutput)
def get_report(report_id: UUID, user: dict = Depends(actor)):
    return public_value(service().detail(user, report_id))


@router.delete("/{report_id}", status_code=204)
def delete_report(report_id: UUID, request: Request, user: dict = Depends(actor)):
    service().remove(user, report_id, correlation(request))
    return Response(status_code=204)


@router.get("/{report_id}/export")
def export_report(report_id: UUID, user: dict = Depends(actor)):
    content = (
        service().export(user, report_id, settings.public_api_origin).encode("utf8")
    )
    return Response(
        content,
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="informe-{report_id}.md"',
            "X-Content-SHA256": hashlib.sha256(content).hexdigest(),
            "Cache-Control": "no-store",
        },
    )


@router.get("/{report_id}/references", response_model=ReferenceIndex)
def reference_index(report_id: UUID, user: dict = Depends(actor)):
    content = json.dumps(
        service().references(user, report_id), ensure_ascii=False, allow_nan=False
    ).encode("utf8")
    return Response(
        content,
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="referencias-{report_id}.json"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/{report_id}/references/{kind}", response_model=EvidenceReference)
def get_reference(
    report_id: UUID,
    kind: Literal["result", "scene", "dataset", "model", "processing", "job"],
    user: dict = Depends(actor),
):
    return service().reference(user, report_id, kind)
