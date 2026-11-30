"""Authenticated boundary for requesting and inspecting satellite acquisitions."""

import hashlib
from datetime import date, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict

from app.auth import verify_access_token
from app.config import settings
from app.database import database
from app.observability import event
from domain.satellite_acquisition import validate_period
from infrastructure.satellite_jobs import (
    JobConflict,
    JobLimit,
    LakeUnavailable,
    SatelliteJobs,
)
from app.scientific_contracts import (
    AcquisitionJobOutput,
    AcquisitionListOutput,
    AcquisitionStatusOutput,
)

router = APIRouter(tags=["Satellite"], dependencies=[Depends(verify_access_token)])
REQUEST_ROLES = {"admin", "administrador", "supervisor", "investigador"}


class AcquisitionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_date: date
    end_date: date


def repository():
    if database is None:
        raise HTTPException(503, "Base de datos sin configurar.")
    return SatelliteJobs(database)


def can_request(user):
    return user.get("role") in REQUEST_ROLES


@router.get(
    "/api/v1/satellite-acquisition/status", response_model=AcquisitionStatusOutput
)
def acquisition_status(response: Response, user: dict = Depends(verify_access_token)):
    response.headers["Cache-Control"] = "no-store"
    ready = bool(settings.satellite_acquisition_enabled and repository().ready())
    today = datetime.now(ZoneInfo("America/Santiago")).date()
    return {
        "available": ready,
        "can_request": can_request(user),
        "reason": (
            None
            if ready
            else (
                "worker_unavailable"
                if settings.satellite_acquisition_enabled
                else "disabled"
            )
        ),
        "max_period_days": 31,
        "max_scenes_per_station": 3,
        "max_jobs_per_account_per_day": 4,
        "request_key": str(uuid4()),
        "suggested_start_date": (today - timedelta(days=6)).isoformat(),
        "suggested_end_date": today.isoformat(),
    }


@router.post(
    "/api/v1/lakes/{lake_id}/satellite-jobs",
    status_code=202,
    response_model=AcquisitionJobOutput,
)
def submit_acquisition(
    lake_id: UUID,
    body: AcquisitionInput,
    request: Request,
    response: Response,
    idempotency_key: UUID = Header(alias="X-Idempotency-Key"),
    user: dict = Depends(verify_access_token),
):
    response.headers["Cache-Control"] = "no-store"
    if not can_request(user):
        raise HTTPException(
            403,
            "Tu cuenta solo permite consultar resultados; solicita permiso de investigación.",
        )
    try:
        validate_period(
            body.start_date,
            body.end_date,
            datetime.now(ZoneInfo("America/Santiago")).date(),
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    jobs = repository()
    if not settings.satellite_acquisition_enabled or not jobs.ready():
        raise HTTPException(
            503,
            "La descarga satelital aún no está habilitada o el worker no está disponible.",
        )
    peer = request.client.host if request.client else "unknown"
    peer_hash = hashlib.sha256(peer.encode()).hexdigest()
    try:
        result = jobs.submit(
            lake_id,
            UUID(user["sub"]),
            idempotency_key,
            peer_hash,
            body.start_date,
            body.end_date,
        )
        event("satellite_job_queued", job_id=result["id"])
        return result
    except LakeUnavailable:
        raise HTTPException(404, "Lago no disponible.") from None
    except JobConflict:
        raise HTTPException(
            409,
            "Ya existe un trabajo para este lago o la clave de solicitud corresponde a otro período.",
        ) from None
    except JobLimit:
        raise HTTPException(
            429,
            "Se alcanzó el límite de trabajos; vuelve a intentarlo más tarde.",
            headers={"Retry-After": "3600"},
        ) from None


@router.get(
    "/api/v1/lakes/{lake_id}/satellite-jobs", response_model=AcquisitionListOutput
)
def list_acquisitions(lake_id: UUID, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"items": repository().list(lake_id)}
