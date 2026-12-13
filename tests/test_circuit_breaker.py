"""Redis-backed circuit-breaker coordination tests."""

import asyncio
import os
import uuid

import pytest
from redis.asyncio import Redis

from app.resilience.circuit_breaker import CircuitBreakerRegistry


@pytest.mark.skipif(
    not os.getenv("REDIS_TEST_URL"),
    reason="REDIS_TEST_URL is not configured.",
)
def test_redis_allows_only_one_half_open_probe() -> None:
    async def run() -> None:
        redis = Redis.from_url(os.environ["REDIS_TEST_URL"], decode_responses=True)
        prefix = f"circuit-test-{uuid.uuid4().hex}"
        breaker = CircuitBreakerRegistry(
            redis,
            key_prefix=prefix,
            failure_threshold=1,
            recovery_timeout_seconds=0.02,
        )
        try:
            await breaker.record_failure("openai")
            assert not await breaker.allow_request("openai")
            await asyncio.sleep(0.03)

            probes = await asyncio.gather(
                *(breaker.allow_request("openai") for _ in range(12))
            )
            assert sum(probes) == 1

            await breaker.record_success("openai")
            assert await breaker.allow_request("openai")
        finally:
            await redis.delete(f"{prefix}:resilience:circuit:openai")
            await redis.aclose()

    asyncio.run(run())


def test_in_memory_breaker_allows_only_one_concurrent_half_open_probe() -> None:
    async def run() -> None:
        breaker = CircuitBreakerRegistry(
            failure_threshold=1,
            recovery_timeout_seconds=0,
        )
        await breaker.record_failure("openai")
        probes = await asyncio.gather(
            *(breaker.allow_request("openai") for _ in range(16))
        )
        assert sum(probes) == 1

    asyncio.run(run())
