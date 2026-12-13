"""Tests for provider registry selection and model discovery."""

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.fakes import FakeProvider


class NamedFakeProvider(FakeProvider):
    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name


def test_request_can_select_a_provider(settings) -> None:
    openai_provider = NamedFakeProvider("openai")
    anthropic_provider = NamedFakeProvider("anthropic")
    application = create_app(
        settings=settings,
        providers={
            "openai": openai_provider,
            "anthropic": anthropic_provider,
        },
    )

    with TestClient(application) as client:
        response = client.post(
            "/v1/chat/completions",
            json={
                "provider": "anthropic",
                "messages": [{"role": "user", "content": "Hello"}],
            },
        )

    assert response.status_code == 200
    assert anthropic_provider.last_request is not None
    assert anthropic_provider.last_request.model == settings.anthropic_model
    assert openai_provider.last_request is None


def test_models_endpoint_lists_registered_provider_models() -> None:
    settings = Settings(
        _env_file=None,
        default_provider="openai",
        openai_api_key="test-key",
        anthropic_api_key="test-key",
    )
    application = create_app(
        settings=settings,
        providers={
            "openai": NamedFakeProvider("openai"),
            "anthropic": NamedFakeProvider("anthropic"),
        },
    )

    with TestClient(application) as client:
        response = client.get("/v1/models")

    assert response.status_code == 200
    models = {(item["id"], item["owned_by"]) for item in response.json()["data"]}
    assert ("gpt-4o-mini", "openai") in models
    assert (settings.anthropic_model, "anthropic") in models


def test_request_rejects_unknown_provider(client: TestClient) -> None:
    response = client.post(
        "/v1/chat/completions",
        json={
            "provider": "unknown",
            "messages": [{"role": "user", "content": "Hello"}],
        },
    )

    assert response.status_code == 422
