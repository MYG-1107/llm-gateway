"""Health endpoint tests."""

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.providers.openai import OpenAIProvider


def test_liveness_returns_ok(client: TestClient) -> None:
    response = client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_checks_provider_database_and_redis(client: TestClient) -> None:
    response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "provider": "openai",
        "database": "ready",
        "rate_limiter": "ready",
    }


def test_readiness_fails_without_provider_credentials(settings: Settings) -> None:
    settings = Settings(
        _env_file=None,
        openai_api_key=None,
        database_url=settings.database_url,
        admin_api_token="admin-test-token",
    )
    application = create_app(settings=settings, provider=OpenAIProvider(settings))

    with TestClient(application) as test_client:
        response = test_client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["detail"]["reason"] == "provider_not_configured"



def test_admin_provider_health_is_protected_and_reports_circuit_state(client) -> None:
    unauthorized = client.get("/admin/v1/provider-health")
    assert unauthorized.status_code == 401

    response = client.get(
        "/admin/v1/provider-health",
        headers={"X-Admin-Token": "admin-test-token"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["default_provider"] == "openai"
    assert body["providers"][0]["provider"] == "openai"
    assert body["providers"][0]["circuit"]["state"] == "closed"



def test_readiness_fails_when_redis_reports_unavailable(client, monkeypatch) -> None:
    async def ping_unavailable() -> bool:
        return False

    monkeypatch.setattr(client.app.state.rate_limiter, "ping", ping_unavailable)

    response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["detail"]["reason"] == "redis_unavailable"


def test_readiness_fails_when_database_is_unavailable(client) -> None:
    class UnavailableSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def execute(self, *_args):
            raise ConnectionError("database unavailable")

    class UnavailableSessionFactory:
        def __call__(self):
            return UnavailableSession()

    client.app.state.session_factory = UnavailableSessionFactory()

    response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["detail"]["reason"] == "dependency_unavailable"
