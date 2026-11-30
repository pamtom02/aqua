import logging
from uuid import UUID

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import app
from app.observability import install_safe_logs

logger = logging.getLogger("app.synthetic_diagnostic")


def test_unhandled_failure_hides_secrets_and_preserves_safe_correlation(caplog):
    secret = "synthetic-secret-not-for-responses-or-logs"

    async def fail():
        try:
            raise RuntimeError(secret)
        except RuntimeError:
            logger.exception("Synthetic controlled error: %s", secret)
            raise

    app.add_api_route("/api/v1/_test-private-failure", fail, methods=["GET"])
    route = app.routes[-1]
    try:
        install_safe_logs()
        with caplog.at_level(logging.INFO), TestClient(app) as client:
            response = client.get(
                "/api/v1/_test-private-failure?private=" + secret,
                headers={"X-Correlation-ID": secret},
            )
        assert response.status_code == 500
        UUID(response.headers["x-correlation-id"])
        assert response.json()["correlation_id"] == response.headers["x-correlation-id"]
        assert secret not in response.text and secret not in caplog.text
        assert "correlation_id" in caplog.text
        assert "Traceback" not in caplog.text
    finally:
        app.router.routes.remove(route)


def test_http_500_detail_is_not_public_and_validation_never_echoes_input():
    async def fail():
        raise HTTPException(500, "Database password=synthetic-private-credential")

    app.add_api_route("/api/v1/_test-http-failure", fail, methods=["GET"])
    route = app.routes[-1]
    try:
        with TestClient(app) as client:
            response = client.get("/api/v1/_test-http-failure")
        assert response.status_code == 500
        assert "synthetic-private" not in response.text
        assert response.json()["correlation_id"]
    finally:
        app.router.routes.remove(route)
