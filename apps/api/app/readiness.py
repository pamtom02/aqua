"""Authenticated diagnostic with bounded calls and no internal configuration."""

import asyncio

import httpx
from fastapi import APIRouter, Depends
from starlette.responses import JSONResponse

from app.auth import verify_access_token
from app.config import settings
from app.database import check_database_connection, database
from infrastructure.satellite_jobs import SatelliteJobs

router = APIRouter(tags=["System"])


async def dependency_status(url):
    try:
        async with asyncio.timeout(settings.gateway_timeout_seconds):
            async with httpx.AsyncClient(
                timeout=settings.gateway_timeout_seconds,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                async with client.stream(
                    "GET", url.rstrip("/") + "/health"
                ) as response:
                    return "ok" if response.status_code == 200 else "unavailable"
    except (httpx.HTTPError, TimeoutError):
        return "unavailable"


@router.get("/api/v1/gateway/health", dependencies=[Depends(verify_access_token)])
async def gateway_health():
    from starlette.concurrency import run_in_threadpool

    satellite, scientific, core = await asyncio.gather(
        dependency_status(settings.satellite_service_url),
        dependency_status(settings.scientific_service_url),
        run_in_threadpool(check_database_connection),
    )
    dependencies = {
        "core_database": core["status"],
        "satellite": satellite,
        "scientific": scientific,
    }
    if settings.satellite_acquisition_enabled:
        try:
            ready = database is not None and await run_in_threadpool(
                SatelliteJobs(database).ready
            )
        except Exception:
            ready = False
        dependencies["satellite_estimation_worker"] = "ok" if ready else "unavailable"
    okay = all(value == "ok" for value in dependencies.values())
    return JSONResponse(
        status_code=200 if okay else 503,
        content={
            "status": "ok" if okay else "degraded",
            "revision": settings.app_revision,
            "dependencies": dependencies,
        },
        headers={"Cache-Control": "no-store"},
    )
