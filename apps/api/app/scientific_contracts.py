"""Published contracts used by clients; nullable/optional fields remain explicit."""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class EstimatePointOutput(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: UUID
    lake_id: UUID
    point_id: str
    latitude: float | None = None
    longitude: float | None = None
    value: float = Field(allow_inf_nan=False)
    unit: str
    variable: str
    observed_at: datetime
    status: str
    scene_id: str | None = None
    model_id: str | None = None
    model_version: str | None = None
    dataset_id: str | None = None
    dataset_version: str | None = None
    warnings: list[str]
    source: Literal["satellite_acquisition"] | None = None
    processing_version: str | None = None


class EstimateListOutput(BaseModel):
    items: list[EstimatePointOutput] = Field(max_length=2500)
    measurements: list[dict] = Field(default_factory=list, max_length=2000)
    model_status: Literal["experimental"]
    scope: Literal["historical_dataset_points", "historical_and_satellite_points"]


class AcquisitionSummaryOutput(BaseModel):
    stations: int = Field(default=0, ge=0)
    scenes_checked: int = Field(default=0, ge=0)
    estimates_created: int = Field(default=0, ge=0)
    quality_rejected: int = Field(default=0, ge=0)
    already_available: int = Field(default=0, ge=0)
    stations_without_scenes: int = Field(default=0, ge=0)


class AcquisitionJobOutput(BaseModel):
    id: UUID
    lake_id: UUID
    start_date: date
    end_date: date
    status: Literal["queued", "running", "succeeded", "failed"]
    created_at: datetime
    finished_at: datetime | None
    error_code: str | None
    summary: AcquisitionSummaryOutput | None


class AcquisitionListOutput(BaseModel):
    items: list[AcquisitionJobOutput] = Field(max_length=20)


class AcquisitionStatusOutput(BaseModel):
    available: bool
    can_request: bool
    reason: Literal["disabled", "worker_unavailable"] | None
    max_period_days: int
    max_scenes_per_station: int
    max_jobs_per_account_per_day: int
    request_key: UUID
    suggested_start_date: date
    suggested_end_date: date
