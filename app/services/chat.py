"""Provider selection, bounded retry, and multi-provider failover orchestration."""

import asyncio
from collections.abc import AsyncIterator
import random
import time
from dataclasses import dataclass
from decimal import Decimal

from opentelemetry.trace import Status, StatusCode, Tracer, get_tracer

from app.observability.metrics import GatewayMetrics
from app.providers.base import ChatCompletionProvider, ProviderStreamChunk
from app.providers.errors import (
    ProviderCircuitOpenError,
    ProviderConfigurationError,
    ProviderError,
    ProviderRateLimitError,
    ProviderUnavailableError,
)
from app.resilience.circuit_breaker import CircuitBreakerRegistry
from app.resilience.routing_telemetry import RoutingTelemetry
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
        routing_telemetry: RoutingTelemetry | None = None,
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
        self.routing_telemetry = routing_telemetry or RoutingTelemetry(
            latency_ewma_alpha=latency_ewma_alpha
        )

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

    async def order_routes(
        self,
        routes: list[ProviderRoute],
        *,
        route_costs: dict[tuple[str, str], Decimal] | None = None,
    ) -> list[ProviderRoute]:
        """Rank candidates using fresh shared health, cost, and latency observations.

        Priority mode remains byte-for-byte equivalent to configured route order.
        Optimized modes prefer healthy circuits and lower observed transient-failure
        rates before applying their configured cost or latency objective.
        """
        ordered = list(routes)
        if self.routing_strategy == "priority" or len(ordered) < 2:
            return ordered

        providers = list(dict.fromkeys(route.provider for route in ordered))
        circuit_states = await self.circuit_breaker.snapshot(providers)
        observations = await self.routing_telemetry.snapshot_many(
            [(route.provider, route.model) for route in ordered]
        )

        def common_health(route: ProviderRoute) -> tuple[int, float]:
            circuit_state = circuit_states.get(route.provider, {}).get("state", "unknown")
            circuit_rank = {"closed": 0, "half_open": 1, "open": 2}.get(
                circuit_state,
                0,
            )
            observation = observations.get((route.provider, route.model), {})
            failure_rate = float(observation.get("failure_rate", 0.0))
            return circuit_rank, failure_rate

        indexed = list(enumerate(ordered))
        if self.routing_strategy == "lowest_cost":
            costs = route_costs or {}
            indexed.sort(
                key=lambda item: (
                    *common_health(item[1]),
                    costs.get((item[1].provider, item[1].model), Decimal("Infinity")),
                    item[0],
                )
            )
        elif self.routing_strategy == "lowest_latency":
            def latency_score(item: tuple[int, ProviderRoute]) -> tuple:
                index, route = item
                observation = observations.get((route.provider, route.model), {})
                latency = observation.get("latency_ewma_ms")
                latency_missing = 0 if latency is not None else 1
                circuit_rank, failure_rate = common_health(route)
                return (
                    circuit_rank,
                    latency_missing,
                    failure_rate,
                    float(latency) if latency is not None else float("inf"),
                    index,
                )

            indexed.sort(key=latency_score)
        return [route for _, route in indexed]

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
                    await self.routing_telemetry.record_failure(route.provider, route.model)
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
                    await self.routing_telemetry.record_failure(route.provider, route.model)
                    await self.circuit_breaker.release_probe(route.provider)
                    await self._publish_circuit_state(route.provider)
                    raise
                else:
                    duration = time.perf_counter() - started_at
                    await self.routing_telemetry.record_success(
                        route.provider,
                        route.model,
                        duration,
                    )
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

    async def stream_with_route(
        self,
        request: ChatCompletionRequest,
        *,
        routes: list[ProviderRoute] | None = None,
    ) -> AsyncIterator[ProviderStreamChunk]:
        """Stream one provider route; retry/fail over only before the first emitted event.

        Once any output event has been forwarded, switching providers could splice two
        different model responses together. Post-start failures therefore terminate the
        stream and are surfaced to the caller rather than silently failing over.
        """
        selected_routes = list(routes) if routes is not None else self.resolve_routes(request)
        if not selected_routes:
            raise ProviderConfigurationError()

        attempts = 0
        last_transient_error: ProviderError | None = None
        last_attempted_provider: str | None = None

        for route_index, route in enumerate(selected_routes):
            provider = self.providers[route.provider]
            if not await self.circuit_breaker.allow_request(route.provider):
                await self._publish_circuit_state(route.provider)
                continue

            if route_index > 0 and self.metrics is not None:
                self.metrics.record_fallback(
                    last_attempted_provider or selected_routes[route_index - 1].provider,
                    route.provider,
                )

            normalized_request = request.model_copy(
                update={"provider": None, "model": route.model, "stream": True}
            )
            for retry_index in range(self.max_retries + 1):
                attempts += 1
                last_attempted_provider = route.provider
                emitted_event = False
                received_usage = False
                started_at = time.perf_counter()
                if self.metrics is not None:
                    self.metrics.provider_attempt_started(route.provider)

                try:
                    with self.tracer.start_as_current_span(
                        "llm.provider.stream",
                        record_exception=False,
                        set_status_on_exception=False,
                    ) as span:
                        span.set_attribute("llm.provider", route.provider)
                        span.set_attribute("llm.model", route.model)
                        span.set_attribute("llm.provider.attempt", attempts)
                        try:
                            async for chunk in provider.stream(normalized_request):
                                emitted_event = True
                                received_usage = received_usage or chunk.usage is not None
                                yield ProviderStreamChunk(
                                    content=chunk.content,
                                    tool_calls=chunk.tool_calls,
                                    finish_reason=chunk.finish_reason,
                                    usage=chunk.usage,
                                    response_id=chunk.response_id,
                                    created=chunk.created,
                                    model=chunk.model or route.model,
                                    provider=route.provider,
                                )
                            if not received_usage:
                                raise ProviderUnavailableError()
                        except ProviderError as exc:
                            span.set_status(Status(StatusCode.ERROR, exc.error_code))
                            span.add_event(
                                "provider.stream.failure",
                                {"error.code": exc.error_code},
                            )
                            raise
                        except Exception:
                            span.set_status(
                                Status(StatusCode.ERROR, "provider_stream_unexpected_error")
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
                    await self.routing_telemetry.record_failure(route.provider, route.model)
                    await self.circuit_breaker.record_failure(route.provider)
                    await self._publish_circuit_state(route.provider)
                    last_transient_error = exc
                    if emitted_event:
                        raise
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
                            error_code="provider_stream_cancelled",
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
                            error_code="provider_stream_unexpected_error",
                        )
                    await self.routing_telemetry.record_failure(route.provider, route.model)
                    await self.circuit_breaker.release_probe(route.provider)
                    await self._publish_circuit_state(route.provider)
                    raise
                else:
                    duration = time.perf_counter() - started_at
                    await self.routing_telemetry.record_success(
                        route.provider,
                        route.model,
                        duration,
                    )
                    if self.metrics is not None:
                        self.metrics.provider_attempt_finished(
                            provider=route.provider,
                            duration_seconds=duration,
                        )
                    await self.circuit_breaker.record_success(route.provider)
                    await self._publish_circuit_state(route.provider)
                    return

        if last_transient_error is not None:
            raise last_transient_error
        raise ProviderCircuitOpenError()

    async def complete(self, request: ChatCompletionRequest) -> ChatCompletionResponse:
        """Compatibility method returning only the normalized completion response."""
        outcome = await self.complete_with_route(request)
        return outcome.response

    async def provider_health(self) -> dict:
        """Return provider, circuit, and shared routing-observation diagnostics."""
        states = await self.circuit_breaker.snapshot(list(self.providers))
        observation_routes = [
            (name, self.default_models[name])
            for name in self.providers
            if name in self.default_models
        ]
        observations = await self.routing_telemetry.snapshot_many(observation_routes)
        if self.metrics is not None:
            for provider_name, circuit in states.items():
                self.metrics.set_circuit_state(
                    provider_name,
                    circuit.get("state", "unknown"),
                )
        providers = []
        for name, provider in self.providers.items():
            model = self.default_models.get(name)
            observation = observations.get((name, model), {}) if model else {}
            latency = observation.get("latency_ewma_ms")
            providers.append(
                {
                    "provider": name,
                    "configured": provider.is_configured,
                    "routing_observation_model": model,
                    "observed_latency_ewma_ms": (
                        round(float(latency), 2) if latency is not None else None
                    ),
                    "latency_samples": int(observation.get("latency_samples", 0)),
                    "observed_failure_rate": round(
                        float(observation.get("failure_rate", 0.0)),
                        4,
                    ),
                    "routing_attempts": int(observation.get("attempts", 0)),
                    "routing_successes": int(observation.get("successes", 0)),
                    "routing_failures": int(observation.get("failures", 0)),
                    "routing_observation_age_seconds": (
                        round(float(observation["age_seconds"]), 2)
                        if "age_seconds" in observation
                        else None
                    ),
                    "routing_observation_ttl_seconds": (
                        self.routing_telemetry.observation_ttl_seconds
                    ),
                    "circuit": states.get(
                        name,
                        {"state": "closed", "failure_count": 0},
                    ),
                }
            )
        return {
            "default_provider": self.default_provider,
            "fallback_order": list(self.fallback_providers),
            "routing_strategy": self.routing_strategy,
            "routing_observation_scope": self.routing_telemetry.storage_scope,
            "providers": providers,
        }

    async def aclose(self) -> None:
        """Close every registered provider during application shutdown."""
        for provider in self.providers.values():
            await provider.aclose()
