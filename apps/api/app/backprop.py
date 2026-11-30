"""Authenticated HTTP boundary for persisted real-dataset MLP estimates."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response

from app.auth import verify_access_token
from app.database import database
from infrastructure.real_dataset import PostgresBackpropResults
from app.scientific_contracts import EstimateListOutput

router = APIRouter(tags=["Scientific"], dependencies=[Depends(verify_access_token)])


@router.get("/api/v1/lakes/{lake_id}/estimates",response_model=EstimateListOutput,response_model_exclude_none=True)
def lake_estimates(lake_id: UUID, response: Response, include_satellite: bool = False):
    response.headers["Cache-Control"] = "no-store"
    if database is None:
        raise HTTPException(503, "Base de datos sin configurar.")
    result = PostgresBackpropResults(database).estimates(lake_id, include_satellite=include_satellite)
    if result is None:
        raise HTTPException(404, "Lago no disponible.")
    return result
