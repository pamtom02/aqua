from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.auth import AuthException
from app.auth import router as auth_router
from app.mfa import router as mfa_router
from app.config import settings
from app.dashboard import router as dashboard_router
from app.database import check_database_connection
from app.datasets import router as datasets_router
from app.dependencies import require_permission
from app.gateway import router as gateway_router
from app.handlers import auth_exception_handler, global_exception_handler
from app.http_security import HttpSecurityMiddleware
from app.imports import router as imports_router
from app.lakes import router as lakes_router

# Router de la Tarea S2-135
from app.manifests import router as manifests_router

# Nuevos routers para registrar esquemas en OpenAPI
from app.observations import router as observations_router
from app.organizations import router as organizations_router
from app.scenes import router as scenes_router
from app.stations import router as stations_router
from app.catalog import router as catalog_router
from app.backprop import router as backprop_router
from app.satellite_acquisition import router as satellite_acquisition_router
from app.library import router as library_router
from app.pilot_reports import router as pilot_reports_router
from app.readiness import router as readiness_router
from domain.library import LibraryError
from app.execution_artifacts import router as execution_artifacts_router
from app.executions import router as execution_router
from app.ingestion import router as ingestion_router

tags_metadata = [
    {"name": "System", "description": "Endpoints del sistema."},
    {"name": "Auth", "description": "Autenticación de usuarios."},
    {"name": "Organizations", "description": "Gestión de organizaciones de usuarios."},
    {"name": "Catalog", "description": "Catálogo de lagos y estaciones."},
    {"name": "Dashboard", "description": "Resumen de métricas del dashboard."},
    {"name": "Observations", "description": "Observaciones espectrales."},
    {"name": "Datasets", "description": "Versionado y manifiestos de datasets."},
    {"name": "Manifests", "description": "Trazabilidad y validación criptográfica."},
]

app = FastAPI(
    title="AquaBloom Sur API",
    description="API REST para el manejo de usuarios, control de roles y catálogo de lagos.",
    version="v1",
    servers=[{"url": "/"}],
    openapi_tags=tags_metadata,
)

COMMON_RESPONSES = {
    404: {
        "description": "Not Found",
        "content": {
            "application/json": {
                "example": {"error": "Not Found", "message": "Recurso no encontrado"}
            }
        },
    },
    422: {
        "description": "Validation Error",
        "content": {
            "application/json": {
                "example": {
                    "error": "Validation Error",
                    "message": "Parámetros inválidos",
                    "details": [],
                }
            }
        },
    },
    500: {
        "description": "Internal Server Error",
        "content": {
            "application/json": {
                "example": {"error": "Internal Error", "message": "Error inesperado"}
            }
        },
    },
}


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request, exc):
    safe_message = (
        str(exc.detail)
        if exc.status_code < 500
        else (
            "Dependencia no disponible."
            if exc.status_code in {502, 503, 504}
            else "Error interno del servicio."
        )
    )
    return JSONResponse(
        status_code=exc.status_code,
        headers=exc.headers,
        content={
            "error": "Not Found" if exc.status_code == 404 else "HTTP Error",
            "message": safe_message,
            "correlation_id": getattr(request.state, "correlation_id", None),
        },
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request, exc):
    return JSONResponse(
        status_code=422,
        content={
            "error": "Validation Error",
            "message": "Parámetros de entrada inválidos",
            "details": [
                {
                    "loc": list(item["loc"]),
                    "msg": "Valor inválido.",
                    "type": item["type"],
                }
                for item in exc.errors()
            ],
            "correlation_id": getattr(request.state, "correlation_id", None),
        },
    )


app.add_exception_handler(AuthException, auth_exception_handler)
app.add_exception_handler(Exception, global_exception_handler)


@app.exception_handler(LibraryError)
async def library_exception_handler(request, exc):
    return JSONResponse(
        status_code=exc.status,
        content={
            "error": exc.code,
            "message": str(exc),
            "correlation_id": getattr(request.state, "correlation_id", None),
        },
    )


app.include_router(auth_router)
app.include_router(mfa_router)
app.include_router(backprop_router)
app.include_router(satellite_acquisition_router)
app.include_router(library_router)
app.include_router(pilot_reports_router)
app.include_router(readiness_router)
app.include_router(gateway_router)
app.include_router(organizations_router)
app.include_router(imports_router)
app.include_router(ingestion_router)
app.include_router(execution_router)
app.include_router(execution_artifacts_router)
app.include_router(lakes_router)
app.include_router(stations_router)
app.include_router(scenes_router)
app.include_router(catalog_router, tags=["Catalog"])
app.include_router(dashboard_router)
app.include_router(observations_router, responses=COMMON_RESPONSES)
app.include_router(datasets_router, responses=COMMON_RESPONSES)
app.include_router(manifests_router, responses=COMMON_RESPONSES)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "Accept",
        "X-Idempotency-Key",
        "X-Correlation-ID",
    ],
    expose_headers=["X-Correlation-ID", "X-Content-SHA256"],
)
app.add_middleware(HttpSecurityMiddleware)


@app.get("/")
def read_root():
    return {"message": f"API inicializada en ambiente: {settings.environment}"}


@app.get("/api/v1/health", tags=["System"])
def health_check():
    db_status = check_database_connection()
    body = {
        "service": "AquaBloom Sur",
        "version": "v1",
        "revision": settings.app_revision,
        "status": "ok" if db_status["status"] == "ok" else "degraded",
        "database": db_status,
    }
    return JSONResponse(
        status_code=200 if db_status["status"] == "ok" else 503, content=body
    )


@app.get(
    "/api/test-permission",
    dependencies=[Depends(require_permission("admin"))],
    tags=["System"],
)
def test_permission_route() -> dict:
    return {"message": "Acceso permitido. Tienes el rol correcto."}


@app.get("/health/live", tags=["System"])
def liveness():
    return {"status": "ok", "service": "AquaBloom Sur"}
