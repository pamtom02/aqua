"""Authenticated HTTP boundary for persisted real-dataset MLP estimates."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response

from app.auth import verify_access_token
from app.database import database
from infrastructure.real_dataset import PostgresBackpropResults

router = APIRouter(tags=["Scientific"], dependencies=[Depends(verify_access_token)])


@router.get("/api/v1/lakes/{lake_id}/estimates")
def lake_estimates(lake_id: UUID, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if database is None:
        raise HTTPException(503, "Base de datos sin configurar.")
    result = PostgresBackpropResults(database).estimates(lake_id)
    if result is None:
        raise HTTPException(404, "Lago no disponible.")
    return result
