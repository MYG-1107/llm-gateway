"""Chat-completion API tests."""

from fastapi.testclient import TestClient

from app.main import create_app
from app.providers.errors import ProviderRateLimitError
from tests.fakes import FakeProvider


def test_chat_completion_returns_normalized_response(client: TestClient) -> None:
    response = client.post(
        "/v1/chat/completions",
        json={
            "model": "test-model",
            "messages": [{"role": "user", "content": "Hello"}],
            "temperature": 0.2,
            "max_tokens": 32,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["object"] == "chat.completion"
    assert body["model"] == "test-model"
    assert body["choices"][0]["message"]["content"] == (
        "This is a deterministic test response."
    )
    assert body["usage"]["total_tokens"] == 18


def test_gateway_applies_default_model_when_omitted(client: TestClient) -> None:
    response = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "Hello"}]},
    )

    assert response.status_code == 200
    assert response.json()["model"] == "test-model"


def test_provider_errors_use_stable_error_envelope(settings) -> None:
    provider = FakeProvider(error=ProviderRateLimitError())
    application = create_app(settings=settings, provider=provider)
    with TestClient(application) as test_client:
        response = test_client.post(
            "/v1/chat/completions",
            json={"messages": [{"role": "user", "content": "Hello"}]},
        )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_rate_limited"
    assert "rate-limited" in response.json()["error"]["message"]


def test_invalid_chat_payload_is_rejected(client: TestClient) -> None:
    response = client.post("/v1/chat/completions", json={"messages": []})

    assert response.status_code == 422
