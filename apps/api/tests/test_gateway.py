import asyncio
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app import gateway
from app.auth import verify_access_token
from app.main import app

client = TestClient(app)
CORRELATION = "11111111-1111-4111-8111-111111111111"


@pytest.fixture(autouse=True)
def gateway_identity(monkeypatch):
    app.dependency_overrides[verify_access_token] = lambda: {
        "sub": "test-user",
        "role": "investigador",
    }
    monkeypatch.setattr(
        gateway.settings, "internal_service_token", SecretStr("test-internal-only")
    )
    monkeypatch.setattr(gateway, "request_budget", lambda *args: None)
    yield
    app.dependency_overrides.clear()


def mock_upstream(monkeypatch, handler):
    original = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs),
    )


@pytest.mark.parametrize(
    "service,setting",
    [("satellite", "satellite_service_url"), ("scientific", "scientific_service_url")],
)
def test_gateway_forwards_identity_and_correlation_id(monkeypatch, service, setting):
    captured = []

    def handler(request):
        captured.append(request)
        return httpx.Response(
            202, content=b"accepted", headers={"Set-Cookie": "must-not-be-forwarded"}
        )

    mock_upstream(monkeypatch, handler)
    monkeypatch.setattr(
        gateway.settings, setting, f"https://{service}.example.test/base"
    )
    response = client.post(
        f"/api/v1/{service}/jobs?mode=async",
        json={"lake_id": "lake-1"},
        headers={
            "Authorization": "Bearer user-jwt",
            "X-Correlation-ID": CORRELATION,
            "X-Internal-Token": "attacker-supplied",
        },
    )
    assert response.status_code == 202 and response.content == b"accepted"
    request = captured[0]
    assert (
        request.method == "POST"
        and str(request.url) == f"https://{service}.example.test/base/jobs?mode=async"
    )
    assert request.headers["authorization"] == "Bearer user-jwt"
    assert request.headers["x-internal-token"] == "test-internal-only"
    assert request.headers["x-correlation-id"] == CORRELATION
    assert response.headers["x-correlation-id"] == CORRELATION
    assert "set-cookie" not in response.headers
    assert request.content == b'{"lake_id":"lake-1"}'


def test_gateway_generates_correlation_id_when_missing(monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200)

    mock_upstream(monkeypatch, handler)
    response = client.get("/api/v1/satellite/status")
    UUID(response.headers["x-correlation-id"])
    assert (
        requests[0].headers["x-correlation-id"] == response.headers["x-correlation-id"]
    )


@pytest.mark.parametrize(
    "kind,expected",
    [
        ("timeout", 504),
        ("network", 502),
        ("redirect", 502),
        ("large", 502),
        ("compressed", 502),
        ("private_error", 500),
    ],
)
def test_dependency_failures_are_bounded_and_correlated(monkeypatch, kind, expected):
    secret = "synthetic-provider-secret-must-not-leak"
    monkeypatch.setattr(gateway.settings, "gateway_timeout_seconds", 0.1)

    async def handler(request):
        if kind == "timeout":
            await asyncio.sleep(0.5)
        if kind == "network":
            raise httpx.ConnectError(secret)
        if kind == "redirect":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1/"})
        if kind == "large":
            return httpx.Response(200, content=b"x" * (2 * 1024 * 1024 + 1))
        if kind == "compressed":
            return httpx.Response(200, headers={"Content-Encoding": "gzip"})
        if kind == "private_error":
            return httpx.Response(
                500, text=secret, headers={"X-Internal-Token": secret}
            )
        return httpx.Response(200)

    mock_upstream(monkeypatch, handler)
    response = client.get(
        "/api/v1/scientific/test", headers={"X-Correlation-ID": CORRELATION}
    )
    assert response.status_code == expected
    assert secret not in response.text and secret not in str(response.headers)
    assert response.json()["correlation_id"] == CORRELATION


def test_read_only_user_cannot_trigger_processing(monkeypatch):
    app.dependency_overrides[verify_access_token] = lambda: {
        "sub": "reader",
        "role": "auditor",
    }

    def handler(request):
        raise AssertionError("A read-only user reached a private processing service")

    mock_upstream(monkeypatch, handler)
    assert (
        client.post(
            "/api/v1/satellite/tasks/measurement-summary", json={"measurements": [1]}
        ).status_code
        == 403
    )


@pytest.mark.parametrize("failed", [None, "satellite", "scientific"])
def test_gateway_health_identifies_each_dependency_without_private_config(
    monkeypatch, failed
):
    from app import readiness

    monkeypatch.setattr(
        readiness, "check_database_connection", lambda: {"status": "ok"}
    )
    monkeypatch.setattr(readiness.settings, "satellite_acquisition_enabled", False)
    monkeypatch.setattr(readiness.settings, "app_revision", "a" * 40)

    def handler(request):
        unavailable = failed and failed in request.url.host
        return httpx.Response(503 if unavailable else 200)

    mock_upstream(monkeypatch, handler)
    response = client.get("/api/v1/gateway/health")
    assert response.status_code == (503 if failed else 200)
    data = response.json()
    assert data["revision"] == "a" * 40
    assert data["dependencies"]["core_database"] == "ok"
    for name in ["satellite", "scientific"]:
        assert data["dependencies"][name] == ("unavailable" if failed == name else "ok")
    assert "kuberoapp" not in response.text and "internal" not in response.text
