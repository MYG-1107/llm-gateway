"""Tests for deployment preflight and post-deployment smoke acceptance tools."""

from __future__ import annotations

from scripts.deployment_preflight import run_preflight
from scripts.post_deploy_smoke import HttpResult, run_smoke_checks


def production_environment() -> dict[str, str]:
    return {
        "APP_ENV": "production",
        "ADMIN_API_TOKEN": "A9!vK2#qR7$xP4@tM8^nD3&zF6*wH12!",
        "POSTGRES_PASSWORD": "Pg!7mQ2$kR9@vL4#xT8^nC3&wF6*zH1",
        "GRAFANA_ADMIN_PASSWORD": "Gf@8rL3!pS6#xV1$kQ9^mD4&wH7*zT2",
        "ALLOWED_HOSTS": '["gateway.example.com","gateway"]',
        "PUBLIC_HOSTNAME": "gateway.example.com",
        "DATABASE_URL": "postgresql+asyncpg://gateway:secret@postgres:5432/llm_gateway",
        "REDIS_URL": "rediss://redis.internal:6379/0",
        "GATEWAY_IMAGE": "ghcr.io/example/llm-gateway@sha256:" + ("a" * 64),
        "DEFAULT_PROVIDER": "openai",
        "OPENAI_API_KEY": "provider-secret-value",
        "METRICS_BEARER_TOKEN": "Mt!5rQ8#vL2$kX9^pD4&wH7*zS3@cN18#",
        "HSTS_ENABLED": "true",
    }


def test_production_preflight_accepts_valid_digest_pinned_configuration() -> None:
    results = run_preflight(production_environment())

    assert not [result for result in results if result.level == "error"]
    assert not [result for result in results if result.level == "warning"]


def test_production_preflight_rejects_wildcards_loopback_and_mutable_images() -> None:
    environment = production_environment()
    environment["ALLOWED_HOSTS"] = '["*"]'
    environment["DATABASE_URL"] = "postgresql+asyncpg://gateway:secret@localhost:5432/db"
    environment["REDIS_URL"] = "redis://127.0.0.1:6379/0"
    environment["GATEWAY_IMAGE"] = "ghcr.io/example/llm-gateway:latest"

    results = run_preflight(environment)
    failed = {result.name for result in results if result.level == "error"}

    assert {"ALLOWED_HOSTS", "DATABASE_URL", "REDIS_URL", "GATEWAY_IMAGE"} <= failed


def test_production_preflight_rejects_reused_and_placeholder_secrets() -> None:
    environment = production_environment()
    environment["POSTGRES_PASSWORD"] = "replace-with-generated-password"
    environment["GRAFANA_ADMIN_PASSWORD"] = environment["ADMIN_API_TOKEN"]

    results = run_preflight(environment)
    failed = {result.name for result in results if result.level == "error"}

    assert {"POSTGRES_PASSWORD", "SECRET_SEPARATION"} <= failed


def test_production_preflight_rejects_long_but_low_diversity_secret() -> None:
    environment = production_environment()
    environment["ADMIN_API_TOKEN"] = "x" * 48

    results = run_preflight(environment)

    assert any(
        result.name == "ADMIN_API_TOKEN" and result.level == "error"
        for result in results
    )


def test_production_preflight_warns_when_metrics_token_is_not_dedicated() -> None:
    environment = production_environment()
    environment.pop("METRICS_BEARER_TOKEN")

    results = run_preflight(environment)

    assert any(
        result.name == "METRICS_BEARER_TOKEN" and result.level == "warning"
        for result in results
    )


def test_smoke_checks_cover_health_metrics_and_authenticated_models() -> None:
    def fake_request(url: str, headers: dict[str, str], timeout: float) -> HttpResult:
        if url.endswith("/health/live"):
            return HttpResult(200, "application/json", b'{"status":"ok"}')
        if url.endswith("/health/ready"):
            return HttpResult(
                200,
                "application/json",
                b'{"status":"ready","database":"ready","rate_limiter":"ready"}',
            )
        if url.endswith("/metrics"):
            if headers.get("Authorization") == "Bearer metrics-token":
                return HttpResult(200, "text/plain; version=0.0.4", b"# metrics")
            return HttpResult(401, "application/json")
        if url.endswith("/v1/models"):
            if headers.get("Authorization") == "Bearer team-key":
                return HttpResult(200, "application/json", b'{"data":[{"id":"model-a"}]}')
            return HttpResult(401, "application/json")
        return HttpResult(404, "application/json")

    results = run_smoke_checks(
        "https://gateway.example.com",
        "metrics-token",
        "team-key",
        require_api_key=True,
        request_func=fake_request,
    )

    assert len(results) == 6
    assert all(result.level == "pass" for result in results)


def test_smoke_checks_warn_or_fail_when_model_api_key_is_missing() -> None:
    def fake_request(url: str, headers: dict[str, str], timeout: float) -> HttpResult:
        if url.endswith("/health/live"):
            return HttpResult(200, "application/json", b'{"status":"ok"}')
        if url.endswith("/health/ready"):
            return HttpResult(
                200,
                "application/json",
                b'{"status":"ready","database":"ready","rate_limiter":"ready"}',
            )
        if url.endswith("/metrics"):
            return HttpResult(
                200 if headers.get("Authorization") else 401,
                "text/plain" if headers.get("Authorization") else "application/json",
            )
        if url.endswith("/v1/models"):
            return HttpResult(401, "application/json")
        return HttpResult(404, "application/json")

    optional = run_smoke_checks(
        "http://127.0.0.1:8000",
        "metrics-token",
        request_func=fake_request,
    )
    required = run_smoke_checks(
        "http://127.0.0.1:8000",
        "metrics-token",
        require_api_key=True,
        request_func=fake_request,
    )

    assert any(
        result.name == "MODEL_DISCOVERY_AUTHENTICATED" and result.level == "warning"
        for result in optional
    )
    assert any(
        result.name == "MODEL_DISCOVERY_AUTHENTICATED" and result.level == "error"
        for result in required
    )


def test_smoke_checks_reject_invalid_base_url_without_network_calls() -> None:
    def unexpected_request(url: str, headers: dict[str, str], timeout: float) -> HttpResult:
        raise AssertionError("No HTTP request should be made for an invalid base URL.")

    results = run_smoke_checks(
        "https://gateway.example.com/prefix",
        "metrics-token",
        request_func=unexpected_request,
    )

    assert len(results) == 1
    assert results[0].name == "BASE_URL"
    assert results[0].level == "error"
