"""Shared routing-observation unit and Redis coordination tests."""

import asyncio
import os
import uuid

import pytest
from redis.asyncio import Redis

from app.resilience.routing_telemetry import RoutingTelemetry


def test_memory_telemetry_tracks_latency_and_decays_failure_rate() -> None:
    async def run() -> None:
        telemetry = RoutingTelemetry(latency_ewma_alpha=0.2, failure_ewma_alpha=0.2)
        await telemetry.record_failure("openai", "gpt-test")
        first = await telemetry.snapshot("openai", "gpt-test")
        assert first is not None
        assert first["failure_rate"] == pytest.approx(1.0)
        assert "latency_ewma_ms" not in first

        await telemetry.record_success("openai", "gpt-test", 0.100)
        second = await telemetry.snapshot("openai", "gpt-test")
        assert second is not None
        assert second["latency_ewma_ms"] == pytest.approx(100.0)
        assert second["failure_rate"] == pytest.approx(0.8)

        await telemetry.record_success("openai", "gpt-test", 0.200)
        third = await telemetry.snapshot("openai", "gpt-test")
        assert third is not None
        assert third["latency_ewma_ms"] == pytest.approx(120.0)
        assert third["failure_rate"] == pytest.approx(0.64)
        assert third["attempts"] == 3
        assert third["successes"] == 2
        assert third["failures"] == 1

    asyncio.run(run())


def test_observations_expire_after_configured_ttl(monkeypatch) -> None:
    async def run() -> None:
        current_time = [1_000.0]
        monkeypatch.setattr("app.resilience.routing_telemetry.time.time", lambda: current_time[0])
        telemetry = RoutingTelemetry(observation_ttl_seconds=60)
        await telemetry.record_success("openai", "gpt-test", 0.050)
        assert await telemetry.snapshot("openai", "gpt-test") is not None

        current_time[0] += 61
        assert await telemetry.snapshot("openai", "gpt-test") is None

        # A new observation after expiry starts a fresh window instead of inheriting old EWMA.
        await telemetry.record_failure("openai", "gpt-test")
        refreshed = await telemetry.snapshot("openai", "gpt-test")
        assert refreshed is not None
        assert refreshed["attempts"] == 1
        assert refreshed["failure_rate"] == pytest.approx(1.0)

    asyncio.run(run())


def test_model_names_are_hashed_before_being_used_in_redis_keys() -> None:
    telemetry = RoutingTelemetry(key_prefix="gateway")
    key = telemetry._key("openai", "customer supplied/model:name")
    assert key.startswith("gateway:routing:observation:")
    assert "customer supplied" not in key
    assert "model:name" not in key


def test_telemetry_rejects_invalid_configuration() -> None:
    with pytest.raises(ValueError):
        RoutingTelemetry(latency_ewma_alpha=0)
    with pytest.raises(ValueError):
        RoutingTelemetry(failure_ewma_alpha=1.1)
    with pytest.raises(ValueError):
        RoutingTelemetry(observation_ttl_seconds=0)


def test_redis_errors_fall_back_to_worker_local_observations() -> None:
    class UnavailableRedis:
        async def eval(self, *_args):
            raise ConnectionError("Redis is unavailable")

        async def hgetall(self, *_args):
            raise ConnectionError("Redis is unavailable")

    async def run() -> None:
        telemetry = RoutingTelemetry(UnavailableRedis())
        await telemetry.record_success("openai", "gpt-test", 0.080)
        snapshot = await telemetry.snapshot("openai", "gpt-test")
        assert snapshot is not None
        assert snapshot["latency_ewma_ms"] == pytest.approx(80.0)
        assert telemetry.storage_scope == "redis_shared_with_worker_local_fallback"

    asyncio.run(run())


@pytest.mark.skipif(
    not os.getenv("REDIS_TEST_URL"),
    reason="REDIS_TEST_URL is not configured.",
)
def test_redis_observations_are_shared_between_gateway_workers() -> None:
    async def run() -> None:
        first_redis = Redis.from_url(os.environ["REDIS_TEST_URL"], decode_responses=True)
        second_redis = Redis.from_url(os.environ["REDIS_TEST_URL"], decode_responses=True)
        prefix = f"routing-telemetry-test-{uuid.uuid4().hex}"
        first = RoutingTelemetry(first_redis, key_prefix=prefix, observation_ttl_seconds=60)
        second = RoutingTelemetry(second_redis, key_prefix=prefix, observation_ttl_seconds=60)
        key = first._key("openai", "gpt-test")
        try:
            await first.record_success("openai", "gpt-test", 0.100)
            shared = await second.snapshot("openai", "gpt-test")
            assert shared is not None
            assert shared["latency_ewma_ms"] == pytest.approx(100.0)

            await second.record_failure("openai", "gpt-test")
            updated = await first.snapshot("openai", "gpt-test")
            assert updated is not None
            assert updated["failure_rate"] == pytest.approx(0.2)
            assert updated["attempts"] == 2
        finally:
            await first_redis.delete(key)
            await first_redis.aclose()
            await second_redis.aclose()

    asyncio.run(run())
