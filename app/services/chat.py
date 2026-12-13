"""Provider selection, bounded retry, and multi-provider failover orchestration."""

import asyncio
import random
import time
from dataclasses import dataclass
from decimal import Decimal

from opentelemetry.trace import Status, StatusCode, Tracer, get_tracer

from app.observability.metrics import GatewayMetrics
from app.providers.base import ChatCompletionProvider
from app.providers.errors import (
    ProviderCircuitOpenError,
    ProviderConfigurationError,
    ProviderError,
    ProviderRateLimitError,
    ProviderUnavailableError,
)
from app.resilience.circuit_breaker import CircuitBreakerRegistry
from app.schemas import ChatCompletionRequest, ChatCompletionResponse, ModelCard


@dataclass(frozen=True, slots=True)
class ProviderRoute:
    """One provider/model candidate in the configured route order."""

    provider: str
    model: str


@dataclass(frozen=True, slots=True)
class ChatCompletionOutcome:
    """Completion result plus the provider/model that actually served the request."""

    response: ChatCompletionResponse
    provider: str
    model: str
    attempts: int


class ChatCompletionService:
    """Select a route, retry transient failures, and fall back without hiding errors."""

    def __init__(
        self,
        provider: ChatCompletionProvider | None,
        default_model: str,
        *,
        providers: dict[str, ChatCompletionProvider] | None = None,
        default_provider: str | None = None,
        default_models: dict[str, str] | None = None,
        fallback_providers: list[str] | None = None,
        max_retries: int = 1,
        retry_base_seconds: float = 0.25,
        retry_max_seconds: float = 2.0,
        circuit_breaker: CircuitBreakerRegistry | None = None,
        metrics: GatewayMetrics | None = None,
        tracer: Tracer | None = None,
        routing_strategy: str = "priority",
        latency_ewma_alpha: float = 0.2,
    ) -> None:
        registry = providers or ({provider.name: provider} if provider else {})
        if not registry:
            raise ValueError("At least one LLM provider must be registered.")

        selected_default = default_provider or (provider.name if provider else None)
        if selected_default not in registry:
            raise ValueError("The default provider must exist in the provider registry.")
        if max_retries < 0:
            raise ValueError("max_retries must be zero or greater.")
        if retry_base_seconds < 0 or retry_max_seconds < 0:
            raise ValueError("Retry delays must be zero or greater.")
        if routing_strategy not in {"priority", "lowest_cost", "lowest_latency"}:
            raise ValueError("Unsupported routing strategy.")
        if not 0 < latency_ewma_alpha <= 1:
            raise ValueError("latency_ewma_alpha must be in the interval (0, 1].")

        self.providers = registry
        self.default_provider = selected_default
        self.provider = registry[selected_default]
        self.default_model = default_model
        self.default_models = default_models or {
            name: default_model for name in registry
        }
        self.fallback_providers = list(fallback_providers or [])
        self.max_retries = max_retries
        self.retry_base_seconds = retry_base_seconds
        self.retry_max_seconds = retry_max_seconds
        self.circuit_breaker = circuit_breaker or CircuitBreakerRegistry()
        self.metrics = metrics
        self.tracer = tracer or get_tracer("llm_gateway.providers")
        self.routing_strategy = routing_strategy
        self.latency_ewma_alpha = latency_ewma_alpha
        self._latency_ewma_ms: dict[tuple[str, str], float] = {}
        self._latency_samples: dict[tuple[str, str], int] = {}

    @property
    def is_ready(self) -> bool:
        """Readiness means the selected primary provider is configured."""
        return self.provider.is_configured

    def list_models(self) -> list[ModelCard]:
        """Return one configured default model card for each configured provider."""
        return [
            ModelCard(id=self.default_models[name], owned_by=name)
            for name, provider in self.providers.items()
            if provider.is_configured and name in self.default_models
        ]

    def resolve_routes(self, request: ChatCompletionRequest) -> list[ProviderRoute]:
        """Build the priced primary/fallback sequence for this request.

        An explicit provider pins the request to that provider. Otherwise the default
        provider is followed by FALLBACK_PROVIDERS. A caller-supplied model applies to
        the primary only; each fallback uses its own configured default model.
        """
        primary = request.provider or self.default_provider
        provider_names = [primary]
        if request.provider is None:
            provider_names.extend(self.fallback_providers)

        routes: list[ProviderRoute] = []
        seen: set[str] = set()
        for index, name in enumerate(provider_names):
            if name in seen:
                continue
            seen.add(name)
            candidate_provider = self.providers.get(name)
            if candidate_provider is None or not candidate_provider.is_configured:
                if index == 0:
                    raise ProviderConfigurationError()
                continue

            candidate_model = (
                request.model if index == 0 and request.model else self.default_models.get(name)
            )
            if not candidate_model:
                if index == 0:
                    raise ProviderConfigurationError()
                continue
            routes.append(ProviderRoute(provider=name, model=candidate_model))

        if not routes:
            raise ProviderConfigurationError()
        return routes

    def order_routes(
        self,
        routes: list[ProviderRoute],
        *,
        route_costs: dict[tuple[str, str], Decimal] | None = None,
    ) -> list[ProviderRoute]:
        """Apply the configured policy while preserving priority for unresolved ties.

        Cost scores are estimated for the current request by the API layer. Latency scores
        are process-local EWMA observations from previous upstream attempts.
        """
        ordered = list(routes)
        if self.routing_strategy == "priority":
            return ordered

        indexed = list(enumerate(ordered))
        if self.routing_strategy == "lowest_cost":
            costs = route_costs or {}
            indexed.sort(
                key=lambda item: (
                    costs.get((item[1].provider, item[1].model), float("inf")),
                    item[0],
                )
            )
        elif self.routing_strategy == "lowest_latency":
            indexed.sort(
                key=lambda item: (
                    self._latency_ewma_ms.get(
                        (item[1].provider, item[1].model), float("inf")
                    ),
                    item[0],
                )
            )
        return [route for _, route in indexed]

    def record_attempt_latency(
        self,
        route: ProviderRoute,
        duration_seconds: float,
    ) -> None:
        """Update this worker's latency EWMA for an attempted provider/model route."""
        key = (route.provider, route.model)
        sample_ms = max(0.0, duration_seconds * 1000)
        previous = self._latency_ewma_ms.get(key)
        if previous is None:
            self._latency_ewma_ms[key] = sample_ms
        else:
            alpha = self.latency_ewma_alpha
            self._latency_ewma_ms[key] = alpha * sample_ms + (1 - alpha) * previous
        self._latency_samples[key] = self._latency_samples.get(key, 0) + 1

    def _retry_delay(self, retry_index: int) -> float:
        """Return capped exponential backoff with bounded jitter."""
        base = min(
            self.retry_max_seconds,
            self.retry_base_seconds * (2**retry_index),
        )
        return base * random.uniform(0.75, 1.25) if base else 0.0

    async def _publish_circuit_state(self, provider: str) -> None:
        """Refresh the bounded-cardinality Prometheus circuit-state gauge."""
        if self.metrics is None:
            return
        snapshot = await self.circuit_breaker.snapshot([provider])
        self.metrics.set_circuit_state(
            provider,
            snapshot.get(provider, {}).get("state", "unknown"),
        )

    async def complete_with_route(
        self,
        request: ChatCompletionRequest,
        *,
        routes: list[ProviderRoute] | None = None,
    ) -> ChatCompletionOutcome:
        """Execute an optional pre-ranked route with traced attempts and metrics."""
        routes = list(routes) if routes is not None else self.resolve_routes(request)
        if not routes:
            raise ProviderConfigurationError()
        attempts = 0
        last_transient_error: ProviderError | None = None
        last_attempted_provider: str | None = None

        for route_index, route in enumerate(routes):
            provider = self.providers[route.provider]
            if not await self.circuit_breaker.allow_request(route.provider):
                await self._publish_circuit_state(route.provider)
                continue

            if route_index > 0 and self.metrics is not None:
                self.metrics.record_fallback(
                    last_attempted_provider or routes[route_index - 1].provider,
                    route.provider,
                )

            normalized_request = request.model_copy(
                update={"provider": None, "model": route.model}
            )
            for retry_index in range(self.max_retries + 1):
                attempts += 1
                last_attempted_provider = route.provider
                if self.metrics is not None:
                    self.metrics.provider_attempt_started(route.provider)

                started_at = time.perf_counter()
                try:
                    with self.tracer.start_as_current_span(
                        "llm.provider.attempt",
                        record_exception=False,
                        set_status_on_exception=False,
                    ) as span:
                        span.set_attribute("llm.provider", route.provider)
                        span.set_attribute("llm.model", route.model)
                        span.set_attribute("llm.provider.attempt", attempts)
                        try:
                            response = await provider.complete(normalized_request)
                        except ProviderError as exc:
                            span.set_status(Status(StatusCode.ERROR, exc.error_code))
                            span.add_event("provider.failure", {"error.code": exc.error_code})
                            raise
                        except Exception:
                            span.set_status(
                                Status(StatusCode.ERROR, "provider_unexpected_error")
                            )
                            raise
                        else:
                            span.set_status(Status(StatusCode.OK))
                except (ProviderRateLimitError, ProviderUnavailableError) as exc:
                    duration = time.perf_counter() - started_at
                    if self.metrics is not None:
                        self.metrics.provider_attempt_finished(
                            provider=route.provider,
                            duration_seconds=duration,
                            error_code=exc.error_code,
                        )
                    last_transient_error = exc
                    await self.circuit_breaker.record_failure(route.provider)
                    await self._publish_circuit_state(route.provider)
                    if retry_index < self.max_retries:
                        if self.metrics is not None:
                            self.metrics.record_retry(route.provider)
                        delay = self._retry_delay(retry_index)
                        if delay:
                            await asyncio.sleep(delay)
                        continue
                    break
                except asyncio.CancelledError:
                    duration = time.perf_counter() - started_at
                    if self.metrics is not None:
                        self.metrics.provider_attempt_finished(
                            provider=route.provider,
                            duration_seconds=duration,
                            error_code="provider_call_cancelled",
                        )
                    await self.circuit_breaker.release_probe(route.provider)
                    await self._publish_circuit_state(route.provider)
                    raise
                except ProviderError as exc:
                    duration = time.perf_counter() - started_at
                    if self.metrics is not None:
                        self.metrics.provider_attempt_finished(
                            provider=route.provider,
                            duration_seconds=duration,
                            error_code=exc.error_code,
                        )
                    await self.circuit_breaker.release_probe(route.provider)
                    await self._publish_circuit_state(route.provider)
                    raise
                except Exception:
                    duration = time.perf_counter() - started_at
                    if self.metrics is not None:
                        self.metrics.provider_attempt_finished(
                            provider=route.provider,
                            duration_seconds=duration,
                            error_code="provider_unexpected_error",
                        )
                    await self.circuit_breaker.release_probe(route.provider)
                    await self._publish_circuit_state(route.provider)
                    raise
                else:
                    duration = time.perf_counter() - started_at
                    self.record_attempt_latency(route, duration)
                    if self.metrics is not None:
                        self.metrics.provider_attempt_finished(
                            provider=route.provider,
                            duration_seconds=duration,
                        )
                    await self.circuit_breaker.record_success(route.provider)
                    await self._publish_circuit_state(route.provider)
                    return ChatCompletionOutcome(
                        response=response,
                        provider=route.provider,
                        model=route.model,
                        attempts=attempts,
                    )

        if last_transient_error is not None:
            raise last_transient_error
        raise ProviderCircuitOpenError()

    async def complete(self, request: ChatCompletionRequest) -> ChatCompletionResponse:
        """Compatibility method returning only the normalized completion response."""
        outcome = await self.complete_with_route(request)
        return outcome.response

    async def provider_health(self) -> dict:
        """Return provider configuration and circuit state for admin diagnostics."""
        states = await self.circuit_breaker.snapshot(list(self.providers))
        if self.metrics is not None:
            for provider_name, circuit in states.items():
                self.metrics.set_circuit_state(
                    provider_name,
                    circuit.get("state", "unknown"),
                )
        return {
            "default_provider": self.default_provider,
            "fallback_order": list(self.fallback_providers),
            "routing_strategy": self.routing_strategy,
            "providers": [
                {
                    "provider": name,
                    "configured": provider.is_configured,
                    "observed_latency_ewma_ms": (
                        round(
                            self._latency_ewma_ms[(name, self.default_models[name])],
                            2,
                        )
                        if name in self.default_models
                        and (name, self.default_models[name]) in self._latency_ewma_ms
                        else None
                    ),
                    "latency_samples": (
                        self._latency_samples.get((name, self.default_models[name]), 0)
                        if name in self.default_models
                        else 0
                    ),
                    "circuit": states.get(name, {"state": "closed", "failure_count": 0}),
                }
                for name, provider in self.providers.items()
            ],
        }

    async def aclose(self) -> None:
        """Close every registered provider during application shutdown."""
        for provider in self.providers.values():
            await provider.aclose()
