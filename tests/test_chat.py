"""Authenticated chat-completion and quota tests."""

from fastapi.testclient import TestClient

from app.providers.errors import ProviderRateLimitError
from tests.fakes import FakeProvider, FakeRateLimiter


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


def test_gateway_applies_default_model_and_output_ceiling(
    client: TestClient,
    fake_provider: FakeProvider,
) -> None:
    response = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "Hello"}]},
    )

    assert response.status_code == 200
    assert response.json()["model"] == "test-model"
    assert fake_provider.last_request is not None
    assert fake_provider.last_request.max_tokens == 1024


def test_provider_errors_refund_reserved_tokens(
    client: TestClient,
    fake_provider: FakeProvider,
    fake_limiter: FakeRateLimiter,
) -> None:
    fake_provider.error = ProviderRateLimitError()
    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "Hello"}],
            "max_tokens": 32,
        },
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_rate_limited"
    assert fake_limiter.consumed
    assert fake_limiter.refunds
    assert fake_limiter.refunds[-1]["tokens"] == 41


def test_team_rate_limit_returns_429_and_retry_after(
    client: TestClient,
    fake_limiter: FakeRateLimiter,
) -> None:
    fake_limiter.allowed = False
    response = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "Hello"}]},
    )

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "7"
    assert response.json()["detail"]["error"] == "rate_limit_exceeded"


def test_chat_requires_a_valid_team_api_key(client: TestClient) -> None:
    client.headers.pop("Authorization", None)
    response = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "Hello"}]},
    )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_invalid_chat_payload_is_rejected(client: TestClient) -> None:
    response = client.post("/v1/chat/completions", json={"messages": []})

    assert response.status_code == 422
