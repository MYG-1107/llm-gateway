"""Low-cardinality Prometheus metrics for gateway operations."""

import re

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from prometheus_client.exposition import CONTENT_TYPE_LATEST


_ERROR_CODE = re.compile(r"[^a-zA-Z0-9_]+")


class GatewayMetrics:
    """Own an isolated Prometheus registry and its gateway metric instruments.

    Metric labels deliberately exclude prompts, API keys, team identifiers, raw URLs,
    and model identifiers to prevent sensitive-data exposure and cardinality growth.
    """

    CIRCUIT_STATES = ("closed", "open", "half_open", "unknown")

    def __init__(self, registry: CollectorRegistry | None = None) -> None:
        self.registry = registry or CollectorRegistry(auto_describe=True)

        self.http_requests = Counter(
            "llm_gateway_http_requests",
            "Completed HTTP requests handled by the gateway.",
            ("method", "route", "status_code"),
            registry=self.registry,
        )
        self.http_request_duration = Histogram(
            "llm_gateway_http_request_duration_seconds",
            "HTTP request duration in seconds.",
            ("method", "route"),
            registry=self.registry,
        )
        self.http_requests_in_progress = Gauge(
            "llm_gateway_http_requests_in_progress",
            "HTTP requests currently being processed.",
            registry=self.registry,
        )
        self.provider_attempts = Counter(
            "llm_gateway_provider_attempts",
            "Upstream provider attempts.",
            ("provider",),
            registry=self.registry,
        )
        self.provider_failures = Counter(
            "llm_gateway_provider_failures",
            "Failed upstream provider attempts.",
            ("provider", "error_code"),
            registry=self.registry,
        )
        self.provider_attempt_duration = Histogram(
            "llm_gateway_provider_attempt_duration_seconds",
            "Duration of an individual upstream provider attempt.",
            ("provider",),
            registry=self.registry,
        )
        self.provider_retries = Counter(
            "llm_gateway_provider_retries",
            "Retries made after transient provider failures.",
            ("provider",),
            registry=self.registry,
        )
        self.provider_fallbacks = Counter(
            "llm_gateway_provider_fallbacks",
            "Fallback transitions between providers.",
            ("from_provider", "to_provider"),
            registry=self.registry,
        )
        self.provider_completions = Counter(
            "llm_gateway_provider_completions",
            "Successful completions by serving provider.",
            ("provider",),
            registry=self.registry,
        )
        self.tokens = Counter(
            "llm_gateway_tokens",
            "Tokens reported by successful model completions.",
            ("provider", "direction"),
            registry=self.registry,
        )
        self.cost_usd = Counter(
            "llm_gateway_cost_usd",
            "Actual reconciled model cost in USD.",
            ("provider",),
            registry=self.registry,
        )
        self.rate_limit_rejections = Counter(
            "llm_gateway_rate_limit_rejections",
            "Requests rejected by team rate limits.",
            registry=self.registry,
        )
        self.budget_rejections = Counter(
            "llm_gateway_budget_rejections",
            "Requests rejected by team spending budgets.",
            registry=self.registry,
        )
        self.response_cache_events = Counter(
            "llm_gateway_response_cache_events",
            "Provider-neutral response cache activity.",
            ("result",),
            registry=self.registry,
        )
        self.response_cache_tokens = Counter(
            "llm_gateway_response_cache_tokens",
            "Tokens served from cached responses.",
            ("direction",),
            registry=self.registry,
        )
        self.circuit_state = Gauge(
            "llm_gateway_provider_circuit_state",
            "One-hot provider circuit state (closed/open/half_open/unknown).",
            ("provider", "state"),
            registry=self.registry,
        )

    def observe_http_request(
        self,
        *,
        method: str,
        route: str,
        status_code: int,
        duration_seconds: float,
    ) -> None:
        """Record a request using only its matched route template."""
        safe_route = route if route.startswith("/") and len(route) <= 120 else "unmatched"
        self.http_requests.labels(
            method=method.upper(),
            route=safe_route,
            status_code=str(status_code),
        ).inc()
        self.http_request_duration.labels(
            method=method.upper(),
            route=safe_route,
        ).observe(max(0.0, duration_seconds))

    def provider_attempt_started(self, provider: str) -> None:
        self.provider_attempts.labels(provider=provider).inc()

    def provider_attempt_finished(
        self,
        *,
        provider: str,
        duration_seconds: float,
        error_code: str | None = None,
    ) -> None:
        self.provider_attempt_duration.labels(provider=provider).observe(
            max(0.0, duration_seconds)
        )
        if error_code:
            safe_code = _ERROR_CODE.sub("_", error_code)[:48] or "provider_error"
            self.provider_failures.labels(
                provider=provider,
                error_code=safe_code,
            ).inc()

    def record_retry(self, provider: str) -> None:
        self.provider_retries.labels(provider=provider).inc()

    def record_fallback(self, from_provider: str, to_provider: str) -> None:
        self.provider_fallbacks.labels(
            from_provider=from_provider,
            to_provider=to_provider,
        ).inc()

    def record_completion(
        self,
        *,
        provider: str,
        prompt_tokens: int,
        completion_tokens: int,
        actual_cost_usd: float,
    ) -> None:
        self.provider_completions.labels(provider=provider).inc()
        self.tokens.labels(provider=provider, direction="input").inc(
            max(0, prompt_tokens)
        )
        self.tokens.labels(provider=provider, direction="output").inc(
            max(0, completion_tokens)
        )
        self.cost_usd.labels(provider=provider).inc(max(0.0, actual_cost_usd))

    def record_rate_limit_rejection(self) -> None:
        self.rate_limit_rejections.inc()

    def record_budget_rejection(self) -> None:
        self.budget_rejections.inc()

    def record_response_cache_event(self, result: str) -> None:
        """Record a low-cardinality cache outcome."""
        if result in {"hit", "miss", "error", "bypass"}:
            self.response_cache_events.labels(result=result).inc()

    def record_response_cache_hit(
        self,
        *,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> None:
        self.record_response_cache_event("hit")
        self.response_cache_tokens.labels(direction="input").inc(max(0, prompt_tokens))
        self.response_cache_tokens.labels(direction="output").inc(max(0, completion_tokens))

    def set_circuit_state(self, provider: str, state: str) -> None:
        """Set one-hot state for a known provider circuit."""
        safe_state = state if state in self.CIRCUIT_STATES else "unknown"
        for candidate in self.CIRCUIT_STATES:
            self.circuit_state.labels(provider=provider, state=candidate).set(
                1 if candidate == safe_state else 0
            )

    def render(self) -> tuple[bytes, str]:
        """Return Prometheus exposition bytes and the matching media type."""
        return generate_latest(self.registry), CONTENT_TYPE_LATEST
