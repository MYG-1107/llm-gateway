"""Prometheus endpoint, metrics privacy, and OpenTelemetry tracing tests."""

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.config import Settings
from app.observability.tracing import create_tracer_provider, parse_otlp_headers
from app.schemas import ChatCompletionRequest, ChatMessage
from app.services.chat import ChatCompletionService
from tests.fakes import FakeProvider


ADMIN_HEADERS = {"Authorization": "Bearer admin-test-token"}


def test_metrics_endpoint_requires_a_bearer_token(client: TestClient) -> None:
    response = client.get("/metrics")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_metrics_endpoint_exports_route_metrics(client: TestClient) -> None:
    health = client.get("/health/live")
    assert health.status_code == 200

    response = client.get("/metrics", headers=ADMIN_HEADERS)

    assert response.status_code == 200
    assert "text/plain" in response.headers["content-type"]
    assert b"llm_gateway_http_requests_total" in response.content
    assert b'route="/health/live"' in response.content
    assert b'route="/metrics"' not in response.content


def test_metrics_capture_completion_cost_and_tokens_without_prompt_or_team_data(
    client: TestClient,
) -> None:
    private_prompt = "unique-private-prompt-not-for-telemetry"
    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": private_prompt}],
            "max_tokens": 32,
        },
    )
    assert response.status_code == 200

    metrics = client.get("/metrics", headers=ADMIN_HEADERS)
    assert metrics.status_code == 200
    body = metrics.content.decode("utf-8")

    assert "llm_gateway_provider_attempts_total{provider=\"openai\"} 1.0" in body
    assert "llm_gateway_provider_completions_total{provider=\"openai\"} 1.0" in body
    assert "llm_gateway_tokens_total" in body
    assert "llm_gateway_cost_usd_total" in body
    assert private_prompt not in body
    assert client.team_id not in body


def test_provider_attempts_create_spans_without_recording_prompt_content() -> None:
    settings = Settings(_env_file=None, otel_trace_sample_ratio=1.0)
    tracer_provider = create_tracer_provider(settings)
    exporter = InMemorySpanExporter()
    tracer_provider.add_span_processor(SimpleSpanProcessor(exporter))
    fake_provider = FakeProvider()
    service = ChatCompletionService(
        provider=fake_provider,
        default_model="test-model",
        default_provider="openai",
        providers={"openai": fake_provider},
        default_models={"openai": "test-model"},
        tracer=tracer_provider.get_tracer("test.gateway"),
    )
    private_prompt = "private-trace-prompt-must-not-be-recorded"

    try:
        asyncio.run(
            service.complete(
                ChatCompletionRequest(
                    messages=[ChatMessage(role="user", content=private_prompt)]
                )
            )
        )
        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        assert spans[0].name == "llm.provider.attempt"
        assert spans[0].attributes["llm.provider"] == "openai"
        assert spans[0].attributes["llm.model"] == "test-model"
        assert private_prompt not in str(spans[0].attributes)
    finally:
        tracer_provider.shutdown()



def test_otlp_headers_parse_values_with_spaces() -> None:
    headers = parse_otlp_headers("Authorization=Bearer trace-token, x-tenant = gateway")

    assert headers == {
        "Authorization": "Bearer trace-token",
        "x-tenant": "gateway",
    }


def test_grafana_dashboard_json_is_valid_and_contains_core_panels() -> None:
    dashboard_path = (
        Path(__file__).parents[1]
        / "deploy"
        / "observability"
        / "grafana"
        / "dashboards"
        / "llm-gateway-overview.json"
    )
    dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))

    assert dashboard["uid"] == "llm-gateway-overview"
    titles = {panel["title"] for panel in dashboard["panels"]}
    assert "HTTP Latency P95" in titles
    assert "Provider Fallbacks / Second" in titles
    assert "Actual Cost / Hour (USD)" in titles
    assert "HTTP Availability SLI (5m)" in titles
    assert "Availability Error-Budget Burn (5m)" in titles
    assert "Chat Completion Latency P95 (5m)" in titles
    assert "Provider Failure Ratio (5m)" in titles
