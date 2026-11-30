"""Run with the API image; reuse its locked raster/MLP runtime and durable DB."""

import logging
import json
import time

from app.config import settings
from app.database import database
from application.acquire_satellite import process_acquisition
from domain.backprop import BackpropModel
from domain.satellite_acquisition import AcquisitionError
from infrastructure.copernicus import CopernicusProvider
from infrastructure.real_dataset import load_bundle
from infrastructure.satellite_jobs import SatelliteJobs

logger = logging.getLogger("satellite-acquisition")


def consume_once(repository, provider_factory, model):
    repository.heartbeat()
    job = repository.claim()
    if job is None:
        return False
    provider = None
    started = time.monotonic()
    outcome = "failed"
    error_code = None
    try:
        provider = provider_factory()
        summary = process_acquisition(job, repository, provider, model)
        outcome = "succeeded"
        logger.info(
            "Trabajo %s completado: %d estimaciones, %d rechazos de calidad.",
            job["id"],
            summary["estimates_created"],
            summary["quality_rejected"],
        )
    except AcquisitionError as error:
        repository.fail(job, error)
        outcome = (
            "retry_pending" if error.retryable and job["attempts"] < 3 else "failed"
        )
        error_code = error.code
        logger.warning("Trabajo %s: %s.", job["id"], error.code)
    except Exception:
        # Provider/DB exception reprs can contain request or connection data.
        repository.fail(job, AcquisitionError("processing_failed"))
        error_code = "processing_failed"
        logger.error("Trabajo %s falló durante el procesamiento.", job["id"])
    finally:
        if provider is not None:
            provider.close()
        logger.info(
            json.dumps(
                {
                    "event": "satellite_job_attempt_finished",
                    "job_id": str(job["id"]),
                    "status": outcome,
                    "error_code": error_code,
                    "duration_ms": round((time.monotonic() - started) * 1000, 3),
                },
                allow_nan=False,
            )
        )
    return True


def run():
    if (
        not settings.satellite_acquisition_enabled
        or database is None
        or not settings.copernicus_client_id
        or not settings.copernicus_client_secret
        or not settings.copernicus_client_secret.get_secret_value()
    ):
        raise SystemExit(
            "Descarga satelital sin habilitar o configuración privada incompleta."
        )
    _, artifact, _ = load_bundle()
    model = BackpropModel(artifact)
    repository = SatelliteJobs(database)

    def provider():
        return CopernicusProvider(
            settings.copernicus_client_id.get_secret_value(),
            settings.copernicus_client_secret.get_secret_value(),
        )

    while True:
        try:
            worked = consume_once(repository, provider, model)
        except Exception:
            logger.error("Cola satelital no disponible; se reintentará.")
            worked = False
        if not worked:
            time.sleep(5)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run()
