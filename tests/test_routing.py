"""Routing, bounded retry, and provider circuit-breaker tests."""

import asyncio
import time

import pytest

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
