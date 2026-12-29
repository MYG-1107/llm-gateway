"""Authenticated chat-completion and quota tests."""

import json

import pytest
from fastapi.testclient import TestClient

from app.providers.errors import ProviderRateLimitError
from tests.fakes import FakeProvider, FakeRateLimiter
from tests.structured_output_support import STRUCTURED_RESPONSE_FORMAT, STRUCTURED_SCHEMA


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


def test_chat_passes_structured_output_format_to_provider(
    client: TestClient,
    fake_provider: FakeProvider,
    fake_limiter: FakeRateLimiter,
) -> None:
    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "Extract a person record."}],
            "max_tokens": 64,
            "response_format": STRUCTURED_RESPONSE_FORMAT,
        },
    )

    assert response.status_code == 200
    assert fake_provider.last_request is not None
    assert fake_provider.last_request.response_format is not None
    assert (
        fake_provider.last_request.response_format.json_schema.schema_definition
        == STRUCTURED_SCHEMA
    )
    assert fake_limiter.consumed
    # The schema bytes must be included in TPM admission control.
    assert fake_limiter.consumed[-1]["estimated_tokens"] > 64


def test_streaming_chat_returns_openai_compatible_sse_and_settles_usage(
    client: TestClient,
    fake_provider: FakeProvider,
) -> None:
    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "Stream this"}],
            "max_tokens": 32,
            "stream": True,
            "response_format": STRUCTURED_RESPONSE_FORMAT,
        },
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert fake_provider.last_request is not None
    assert fake_provider.last_request.stream is True
    assert fake_provider.last_request.response_format is not None
    assert (
        fake_provider.last_request.response_format.json_schema.schema_definition
        == STRUCTURED_SCHEMA
    )

    data = [
        line.removeprefix("data: ")
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert data[-1] == "[DONE]"
    chunks = [json.loads(item) for item in data[:-1]]
    assert len({chunk["id"] for chunk in chunks}) == 1
    assert len({chunk["model"] for chunk in chunks}) == 1
    assert chunks[0]["choices"][0]["delta"] == {"role": "assistant"}
    assert "".join(
        chunk["choices"][0]["delta"].get("content", "")
        for chunk in chunks
        if chunk["choices"]
    ) == "This is a deterministic test response."
    assert chunks[-1]["choices"] == []
    assert chunks[-1]["usage"] == {
        "prompt_tokens": 10,
        "completion_tokens": 8,
        "total_tokens": 18,
    }

    from datetime import datetime, timezone

    today = datetime.now(timezone.utc).date().isoformat()
    usage_report = client.get(
        f"/admin/v1/teams/{client.team_id}/usage",
        params={"start_date": today, "end_date": today},
        headers={"X-Admin-Token": "admin-test-token"},
    )
    assert usage_report.status_code == 200
    summary = usage_report.json()["summary"]
    assert summary["request_count"] == 1
    assert summary["successful_requests"] == 1
    assert summary["prompt_tokens"] == 10
    assert summary["completion_tokens"] == 8
    assert float(summary["actual_cost_usd"]) == pytest.approx(0.000026)


def test_streaming_provider_failure_emits_sse_error_and_refunds_reservation(
    client: TestClient,
    fake_provider: FakeProvider,
    fake_limiter: FakeRateLimiter,
) -> None:
    fake_provider.error = ProviderRateLimitError()
    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "Stream this"}],
            "max_tokens": 32,
            "stream": True,
        },
    )

    assert response.status_code == 200
    assert '"type":"stream_error"' in response.text
    assert '"code":"upstream_rate_limited"' in response.text
    assert "data: [DONE]" in response.text
    assert fake_limiter.refunds
    assert fake_limiter.refunds[-1]["tokens"] == 47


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


def test_chat_rejects_nonportable_strict_schema(client: TestClient) -> None:
    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "Extract a record."}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "invalid_record",
                    "schema": {
                        "type": "object",
                        "properties": {"name": {"type": "string"}},
                        "required": ["name"],
                    },
                },
            },
        },
    )

    assert response.status_code == 422


def test_invalid_chat_payload_is_rejected(client: TestClient) -> None:
    response = client.post("/v1/chat/completions", json={"messages": []})

    assert response.status_code == 422
