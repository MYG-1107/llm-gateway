"""Health endpoint tests."""

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.providers.openai import OpenAIProvider


def test_liveness_returns_ok(client: TestClient) -> None:
    response = client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_returns_configured_provider(client: TestClient) -> None:
    response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "provider": "fake"}


def test_readiness_fails_without_provider_credentials() -> None:
    settings = Settings(_env_file=None, openai_api_key=None)
    application = create_app(settings=settings, provider=OpenAIProvider(settings))

    with TestClient(application) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["detail"]["reason"] == "provider_not_configured"
