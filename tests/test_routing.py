"""Routing, bounded retry, and provider circuit-breaker tests."""

import asyncio
import time
from decimal import Decimal

import pytest

from app.providers.base import ProviderStreamChunk
from app.providers.errors import (
    ProviderCircuitOpenError,
    ProviderRateLimitError,
    ProviderRequestError,
    ProviderUnavailableError,
)
from app.resilience.circuit_breaker import CircuitBreakerRegistry
from app.schemas import ChatCompletionRequest, ChatMessage
from app.services.chat import ChatCompletionService
from tests.fakes import FakeProvider


class SequencedProvider(FakeProvider):
    """Fake provider that raises configured failures before succeeding."""

    def __init__(self, name: str, errors: list[Exception] | None = None) -> None:
        super().__init__()
        self.name = name
        self.errors = list(errors or [])
        self.calls = 0

    async def complete(self, request):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return await super().complete(request)


def make_request(**kwargs) -> ChatCompletionRequest:
    return ChatCompletionRequest(
        messages=[ChatMessage(role="user", content="Hello")],
        **kwargs,
    )


def make_service(
    primary: SequencedProvider,
    fallback: SequencedProvider,
    *,
    breaker: CircuitBreakerRegistry | None = None,
    retries: int = 0,
    routing_strategy: str = "priority",
) -> ChatCompletionService:
    return ChatCompletionService(
        provider=None,
        default_model="primary-model",
        providers={"openai": primary, "anthropic": fallback},
        default_provider="openai",
        default_models={
            "openai": "primary-model",
            "anthropic": "fallback-model",
        },
        fallback_providers=["anthropic"],
        max_retries=retries,
        retry_base_seconds=0,
        retry_max_seconds=0,
        circuit_breaker=breaker,
        routing_strategy=routing_strategy,
    )


def test_transient_primary_failure_falls_back_to_secondary_provider() -> None:
    primary = SequencedProvider("openai", [ProviderUnavailableError()])
    fallback = SequencedProvider("anthropic")
    service = make_service(primary, fallback)

    outcome = asyncio.run(service.complete_with_route(make_request()))

    assert outcome.provider == "anthropic"
    assert outcome.model == "fallback-model"
    assert outcome.response.model == "fallback-model"
    assert outcome.attempts == 2
    assert primary.calls == 1
    assert fallback.calls == 1


def test_explicit_provider_selection_is_pinned_and_does_not_fail_over() -> None:
    primary = SequencedProvider("openai", [ProviderUnavailableError()])
    fallback = SequencedProvider("anthropic")
    service = make_service(primary, fallback)

    with pytest.raises(ProviderUnavailableError):
        asyncio.run(service.complete_with_route(make_request(provider="openai")))

    assert primary.calls == 1
    assert fallback.calls == 0


def test_transient_error_is_retried_before_fallback() -> None:
    primary = SequencedProvider(
        "openai",
        [ProviderRateLimitError()],
    )
    fallback = SequencedProvider("anthropic")
    service = make_service(primary, fallback, retries=1)

    outcome = asyncio.run(service.complete_with_route(make_request()))

    assert outcome.provider == "openai"
    assert outcome.attempts == 2
    assert primary.calls == 2
    assert fallback.calls == 0


def test_invalid_request_is_not_retried_or_failed_over() -> None:
    primary = SequencedProvider("openai", [ProviderRequestError()])
    fallback = SequencedProvider("anthropic")
    service = make_service(primary, fallback, retries=2)

    with pytest.raises(ProviderRequestError):
        asyncio.run(service.complete_with_route(make_request()))

    assert primary.calls == 1
    assert fallback.calls == 0


def test_open_circuit_blocks_requests_and_half_open_probe_recovers() -> None:
    primary = SequencedProvider("openai", [ProviderUnavailableError()])
    fallback = SequencedProvider("anthropic")
    breaker = CircuitBreakerRegistry(
        failure_threshold=1,
        recovery_timeout_seconds=0.02,
    )
    service = make_service(primary, fallback, breaker=breaker)
    service.fallback_providers = []

    with pytest.raises(ProviderUnavailableError):
        asyncio.run(service.complete_with_route(make_request()))

    with pytest.raises(ProviderCircuitOpenError):
        asyncio.run(service.complete_with_route(make_request()))

    assert primary.calls == 1
    time.sleep(0.03)
    outcome = asyncio.run(service.complete_with_route(make_request()))
    assert outcome.provider == "openai"
    assert primary.calls == 2


def test_fallback_order_deduplicates_primary_provider() -> None:
    primary = SequencedProvider("openai")
    fallback = SequencedProvider("anthropic")
    service = make_service(primary, fallback)
    service.fallback_providers = ["openai", "anthropic", "anthropic"]

    routes = service.resolve_routes(make_request())

    assert [(route.provider, route.model) for route in routes] == [
        ("openai", "primary-model"),
        ("anthropic", "fallback-model"),
    ]


def test_lowest_cost_strategy_uses_estimated_cost_and_keeps_stable_ties() -> None:
    primary = SequencedProvider("openai")
    fallback = SequencedProvider("anthropic")
    service = make_service(primary, fallback, routing_strategy="lowest_cost")
    routes = service.resolve_routes(make_request())

    ordered = asyncio.run(service.order_routes(
        routes,
        route_costs={
            ("openai", "primary-model"): Decimal("0.0005"),
            ("anthropic", "fallback-model"): Decimal("0.0001"),
        },
    ))
    assert [(route.provider, route.model) for route in ordered] == [
        ("anthropic", "fallback-model"),
        ("openai", "primary-model"),
    ]


def test_lowest_cost_strategy_keeps_configured_order_when_costs_tie() -> None:
    service = make_service(
        SequencedProvider("openai"),
        SequencedProvider("anthropic"),
        routing_strategy="lowest_cost",
    )
    routes = service.resolve_routes(make_request())
    ordered = asyncio.run(service.order_routes(
        routes,
        route_costs={
            ("openai", "primary-model"): Decimal("0.0001"),
            ("anthropic", "fallback-model"): Decimal("0.0001"),
        },
    ))
    assert [route.provider for route in ordered] == ["openai", "anthropic"]


def test_lowest_latency_strategy_uses_successful_ewma_samples() -> None:
    async def run() -> None:
        service = make_service(
            SequencedProvider("openai"),
            SequencedProvider("anthropic"),
            routing_strategy="lowest_latency",
        )
        routes = service.resolve_routes(make_request())

        # The second route is faster and should be selected on the next request.
        await service.routing_telemetry.record_success("openai", "primary-model", 0.300)
        await service.routing_telemetry.record_success("anthropic", "fallback-model", 0.100)
        ordered = await service.order_routes(routes)
        assert [route.provider for route in ordered] == ["anthropic", "openai"]

        await service.routing_telemetry.record_success("anthropic", "fallback-model", 0.500)
        observation = await service.routing_telemetry.snapshot("anthropic", "fallback-model")
        assert observation is not None
        assert observation["latency_ewma_ms"] == pytest.approx(180.0)

    asyncio.run(run())


def test_lowest_latency_strategy_penalizes_transient_failures() -> None:
    async def run() -> None:
        service = make_service(
            SequencedProvider("openai"),
            SequencedProvider("anthropic"),
            routing_strategy="lowest_latency",
        )
        routes = service.resolve_routes(make_request())
        await service.routing_telemetry.record_success("openai", "primary-model", 0.050)
        await service.routing_telemetry.record_failure("openai", "primary-model")
        await service.routing_telemetry.record_success("anthropic", "fallback-model", 0.150)

        ordered = await service.order_routes(routes)
        assert [route.provider for route in ordered] == ["anthropic", "openai"]

    asyncio.run(run())


def test_lowest_cost_strategy_penalizes_transient_failures_before_cost() -> None:
    async def run() -> None:
        service = make_service(
            SequencedProvider("openai"),
            SequencedProvider("anthropic"),
            routing_strategy="lowest_cost",
        )
        routes = service.resolve_routes(make_request())
        await service.routing_telemetry.record_failure("openai", "primary-model")
        await service.routing_telemetry.record_success(
            "anthropic",
            "fallback-model",
            0.200,
        )

        ordered = await service.order_routes(
            routes,
            route_costs={
                ("openai", "primary-model"): Decimal("0.00001"),
                ("anthropic", "fallback-model"): Decimal("0.00020"),
            },
        )
        assert [route.provider for route in ordered] == ["anthropic", "openai"]

    asyncio.run(run())


def test_optimized_routes_put_open_circuits_after_closed_candidates() -> None:
    async def run() -> None:
        breaker = CircuitBreakerRegistry(failure_threshold=1, recovery_timeout_seconds=30)
        await breaker.record_failure("openai")
        service = make_service(
            SequencedProvider("openai"),
            SequencedProvider("anthropic"),
            breaker=breaker,
            routing_strategy="lowest_cost",
        )
        routes = service.resolve_routes(make_request())
        ordered = await service.order_routes(
            routes,
            route_costs={
                ("openai", "primary-model"): Decimal("0.00001"),
                ("anthropic", "fallback-model"): Decimal("0.00020"),
            },
        )
        assert [route.provider for route in ordered] == ["anthropic", "openai"]

    asyncio.run(run())


def test_provider_health_exposes_fresh_routing_observations() -> None:
    async def run() -> None:
        service = make_service(
            SequencedProvider("openai"),
            SequencedProvider("anthropic"),
            routing_strategy="lowest_latency",
        )
        await service.routing_telemetry.record_success("openai", "primary-model", 0.075)
        await service.routing_telemetry.record_failure("openai", "primary-model")

        health = await service.provider_health()
        providers = {item["provider"]: item for item in health["providers"]}
        primary = providers["openai"]

        assert health["routing_observation_scope"] == "worker_local_only"
        assert primary["routing_observation_model"] == "primary-model"
        assert primary["observed_latency_ewma_ms"] == pytest.approx(75.0)
        assert primary["observed_failure_rate"] == pytest.approx(0.2)
        assert primary["routing_attempts"] == 2
        assert primary["routing_successes"] == 1
        assert primary["routing_failures"] == 1
        assert primary["routing_observation_age_seconds"] is not None

    asyncio.run(run())


def test_streaming_route_fails_over_before_first_output_event() -> None:
    class StreamingProvider(SequencedProvider):
        async def stream(self, request):
            self.calls += 1
            if self.errors:
                raise self.errors.pop(0)
            async for event in super().stream(request):
                yield event

    primary = StreamingProvider("openai", [ProviderUnavailableError()])
    fallback = StreamingProvider("anthropic")
    service = make_service(primary, fallback)

    async def collect():
        return [event async for event in service.stream_with_route(make_request())]

    events = asyncio.run(collect())
    assert events
    assert all(event.provider == "anthropic" for event in events)
    assert fallback.calls == 1
    assert primary.calls == 1


def test_streaming_route_does_not_fail_over_after_output_begins() -> None:
    class PartialThenFailProvider(SequencedProvider):
        async def stream(self, request):
            self.calls += 1
            yield ProviderStreamChunk(content="partial answer")
            raise ProviderUnavailableError()

    primary = PartialThenFailProvider("openai")
    fallback = SequencedProvider("anthropic")
    service = make_service(primary, fallback)

    async def collect():
        events = []
        async for event in service.stream_with_route(make_request()):
            events.append(event)
        return events

    with pytest.raises(ProviderUnavailableError):
        asyncio.run(collect())

    assert primary.calls == 1
    assert fallback.calls == 0


def test_cancelled_stream_releases_half_open_probe_lease() -> None:
    class BlockingStreamProvider(FakeProvider):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0
            self.started = asyncio.Event()
            self.wait_forever = asyncio.Event()

        async def stream(self, request):
            self.calls += 1
            if self.calls == 1:
                raise ProviderUnavailableError()
            yield ProviderStreamChunk(content="partial")
            self.started.set()
            await self.wait_forever.wait()
            yield ProviderStreamChunk(
                finish_reason="stop",
                usage=None,
            )

    async def run() -> None:
        provider = BlockingStreamProvider()
        fallback = SequencedProvider("anthropic")
        breaker = CircuitBreakerRegistry(
            failure_threshold=1,
            recovery_timeout_seconds=0,
        )
        service = make_service(provider, fallback, breaker=breaker)
        service.fallback_providers = []

        with pytest.raises(ProviderUnavailableError):
            async for _event in service.stream_with_route(make_request()):
                pass

        async def consume_stream() -> None:
            async for _event in service.stream_with_route(make_request()):
                pass

        task = asyncio.create_task(consume_stream())
        await provider.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert await breaker.allow_request("openai") is True
        assert await breaker.allow_request("openai") is False

    asyncio.run(run())


def test_cancelled_half_open_probe_releases_its_lease() -> None:
    class BlockingProvider(FakeProvider):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0
            self.started = asyncio.Event()
            self.wait_forever = asyncio.Event()

        async def complete(self, request):
            self.calls += 1
            if self.calls == 1:
                raise ProviderUnavailableError()
            self.started.set()
            await self.wait_forever.wait()
            return await super().complete(request)

    async def run() -> None:
        provider = BlockingProvider()
        fallback = SequencedProvider("anthropic")
        breaker = CircuitBreakerRegistry(
            failure_threshold=1,
            recovery_timeout_seconds=0,
        )
        service = make_service(provider, fallback, breaker=breaker)
        service.fallback_providers = []

        with pytest.raises(ProviderUnavailableError):
            await service.complete_with_route(make_request())

        task = asyncio.create_task(service.complete_with_route(make_request()))
        await provider.started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        # The cancelled request must release the half-open lease for the next worker.
        assert await breaker.allow_request("openai") is True
        assert await breaker.allow_request("openai") is False
        await breaker.record_success("openai")

    asyncio.run(run())
