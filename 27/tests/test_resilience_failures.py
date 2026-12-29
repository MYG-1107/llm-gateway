"""Dependency-failure policies for distributed gateway components."""

import asyncio

import pytest

from app.rate_limiting.redis_limiter import RedisTokenBucketLimiter
from app.resilience.circuit_breaker import CircuitBreakerRegistry
from app.resilience.routing_telemetry import RoutingTelemetry


class UnavailableRedis:
    async def eval(self, *_args):
        raise ConnectionError("Redis unavailable")

    async def hgetall(self, *_args):
        raise ConnectionError("Redis unavailable")

    async def ping(self):
        raise ConnectionError("Redis unavailable")


def test_rate_limiter_fails_closed_when_redis_is_unavailable() -> None:
    async def scenario() -> None:
        limiter = RedisTokenBucketLimiter(UnavailableRedis())
        with pytest.raises(ConnectionError, match="Redis unavailable"):
            await limiter.consume(
                team_id="team-resilience-test",
                requests_per_minute=10,
                tokens_per_minute=1000,
                estimated_tokens=1,
            )

    asyncio.run(scenario())


def test_circuit_breaker_allows_traffic_but_reports_unknown_state_on_redis_failure() -> None:
    async def scenario() -> None:
        breaker = CircuitBreakerRegistry(
            UnavailableRedis(),
            key_prefix="resilience-test",
            failure_threshold=1,
        )

        # The current policy is fail-open for the provider circuit to avoid turning
        # a Redis outage into an automatic outage for all model traffic.
        assert await breaker.allow_request("openai") is True
        await breaker.record_failure("openai")
        snapshot = await breaker.snapshot(["openai"])
        assert snapshot["openai"]["state"] == "unknown"
        assert snapshot["openai"]["failure_count"] is None

    asyncio.run(scenario())


def test_routing_telemetry_retains_worker_local_observations_during_redis_failure() -> None:
    async def scenario() -> None:
        telemetry = RoutingTelemetry(
            UnavailableRedis(),
            key_prefix="resilience-test",
            observation_ttl_seconds=60,
        )
        await telemetry.record_failure("openai", "test-model")
        await telemetry.record_success("openai", "test-model", 0.125)

        snapshot = await telemetry.snapshot("openai", "test-model")
        assert snapshot is not None
        assert snapshot["attempts"] == 2
        assert snapshot["successes"] == 1
        assert snapshot["failures"] == 1
        assert snapshot["latency_ewma_ms"] == pytest.approx(125.0)
        assert telemetry.storage_scope == "redis_shared_with_worker_local_fallback"

    asyncio.run(scenario())
