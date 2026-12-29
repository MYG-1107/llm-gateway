"""Deployment hardening and request-size enforcement tests."""

import asyncio

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.main import create_app
from app.security.middleware import RequestBodyLimitMiddleware
from tests.fakes import FakeProvider, FakeRateLimiter


def test_application_sets_security_headers(client: TestClient) -> None:
    response = client.get("/health/live")

    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "geolocation=()" in response.headers["permissions-policy"]


def test_production_requires_strong_admin_secret_and_explicit_hosts() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="production",
            admin_api_token="too-short",
            allowed_hosts=["gateway.example.com"],
        )

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="production",
            admin_api_token="x" * 48,
            allowed_hosts=["*"],
        )

    settings = Settings(
        _env_file=None,
        app_env="production",
        admin_api_token="x" * 48,
        allowed_hosts=["gateway.example.com"],
        database_url="sqlite+aiosqlite:///./production-test.db",
    )
    assert settings.app_env == "production"


def test_production_disables_interactive_api_docs() -> None:
    settings = Settings(
        _env_file=None,
        app_env="production",
        admin_api_token="x" * 48,
        allowed_hosts=["gateway.example.com"],
    )
    application = create_app(
        settings=settings,
        provider=FakeProvider(),
        rate_limiter=FakeRateLimiter(),
    )

    assert application.docs_url is None
    assert application.redoc_url is None
    assert application.openapi_url is None


def test_content_length_over_limit_is_rejected_before_request_parsing() -> None:
    settings = Settings(
        _env_file=None,
        openai_api_key="test-key",
        admin_api_token="admin-test-token",
        max_request_body_bytes=1024,
    )
    application = create_app(
        settings=settings,
        provider=FakeProvider(),
        rate_limiter=FakeRateLimiter(),
    )

    with TestClient(application) as test_client:
        response = test_client.post(
            "/v1/chat/completions",
            content=b"x" * 1025,
            headers={"Content-Type": "application/json"},
        )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_body_too_large"


def test_streamed_body_without_content_length_is_limited() -> None:
    async def run() -> list:
        async def downstream(scope, receive, send):
            await receive()
            await receive()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        events = iter(
            [
                {"type": "http.request", "body": b"123456", "more_body": True},
                {"type": "http.request", "body": b"789012", "more_body": False},
            ]
        )
        sent = []

        async def receive():
            return next(events)

        async def send(message):
            sent.append(message)

        middleware = RequestBodyLimitMiddleware(downstream, max_body_bytes=10)
        await middleware(
            {
                "type": "http",
                "method": "POST",
                "path": "/v1/chat/completions",
                "headers": [],
                "asgi": {"version": "3.0"},
            },
            receive,
            send,
        )
        return sent

    sent = asyncio.run(run())
    response_start = next(item for item in sent if item["type"] == "http.response.start")
    assert response_start["status"] == 413


def test_hsts_header_is_opt_in_after_tls_termination(client: TestClient) -> None:
    response = client.get("/health/live")
    assert "strict-transport-security" not in response.headers

    settings = Settings(
        _env_file=None,
        openai_api_key="test-key",
        admin_api_token="admin-test-token",
        hsts_enabled=True,
    )
    application = create_app(
        settings=settings,
        provider=FakeProvider(),
        rate_limiter=FakeRateLimiter(),
    )
    with TestClient(application) as test_client:
        secured = test_client.get("/health/live")
    assert "max-age=31536000" in secured.headers["strict-transport-security"]


def test_trusted_host_middleware_rejects_unlisted_host() -> None:
    settings = Settings(
        _env_file=None,
        openai_api_key="test-key",
        admin_api_token="admin-test-token",
        allowed_hosts=["gateway.example.com"],
    )
    application = create_app(
        settings=settings,
        provider=FakeProvider(),
        rate_limiter=FakeRateLimiter(),
    )

    with TestClient(application) as test_client:
        response = test_client.get("/health/live")

    assert response.status_code == 400


def test_production_blank_metrics_token_falls_back_to_admin_secret() -> None:
    settings = Settings(
        _env_file=None,
        app_env="production",
        admin_api_token="a" * 48,
        metrics_bearer_token="",
        allowed_hosts=["testserver"],
    )
    application = create_app(
        settings=settings,
        provider=FakeProvider(),
        rate_limiter=FakeRateLimiter(),
    )

    with TestClient(application) as test_client:
        response = test_client.get(
            "/metrics",
            headers={"Authorization": f"Bearer {settings.admin_api_token.get_secret_value()}"},
        )

    assert response.status_code == 200
