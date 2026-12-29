"""Redis token bucket integration tests (enabled in CI)."""

import asyncio
import os
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from app.rate_limiting.redis_limiter import RedisTokenBucketLimiter


REDIS_TEST_URL = os.getenv("REDIS_TEST_URL")
pytestmark = pytest.mark.skipif(
    not REDIS_TEST_URL,
    reason="Set REDIS_TEST_URL to run Redis integration tests.",
)


def test_redis_rate_limiter_enforces_token_and_request_buckets() -> None:
    async def scenario() -> None:
        redis = Redis.from_url(REDIS_TEST_URL, decode_responses=True)
        limiter = RedisTokenBucketLimiter(redis, key_prefix="pytest")
        team_id = str(uuid4())
        other_team_id = str(uuid4())
        key_token_team_id = str(uuid4())

        try:
            first = await limiter.consume(
                team_id=team_id,
                requests_per_minute=2,
                tokens_per_minute=10,
                estimated_tokens=6,
            )
            assert first.allowed is True

            token_limited = await limiter.consume(
                team_id=team_id,
                requests_per_minute=2,
                tokens_per_minute=10,
                estimated_tokens=6,
            )
            assert token_limited.allowed is False
            assert token_limited.limit_type == "tokens"
            assert token_limited.retry_after_seconds >= 1

            key_first = await limiter.consume(
                team_id=other_team_id,
                requests_per_minute=10,
                tokens_per_minute=100,
                estimated_tokens=1,
                api_key_id="key-one",
                api_key_requests_per_minute=1,
                api_key_tokens_per_minute=10,
            )
            assert key_first.allowed is True
            key_limited = await limiter.consume(
                team_id=other_team_id,
                requests_per_minute=10,
                tokens_per_minute=100,
                estimated_tokens=1,
                api_key_id="key-one",
                api_key_requests_per_minute=1,
                api_key_tokens_per_minute=10,
            )
            assert key_limited.allowed is False
            assert key_limited.limit_type == "key_requests"
            independent = await limiter.consume(
                team_id=other_team_id,
                requests_per_minute=2,
                tokens_per_minute=10,
                estimated_tokens=6,
            )
            assert independent.allowed is True

            key_token_first = await limiter.consume(
                team_id=key_token_team_id,
                requests_per_minute=10,
                tokens_per_minute=100,
                estimated_tokens=4,
                api_key_id="key-token",
                api_key_requests_per_minute=10,
                api_key_tokens_per_minute=4,
            )
            assert key_token_first.allowed is True

            await limiter.refund_tokens(
                team_id=key_token_team_id,
                tokens=2,
                tokens_per_minute=100,
                api_key_id="key-token",
                api_key_tokens_per_minute=4,
            )
            after_key_refund = await limiter.consume(
                team_id=key_token_team_id,
                requests_per_minute=10,
                tokens_per_minute=100,
                estimated_tokens=2,
                api_key_id="key-token",
                api_key_requests_per_minute=10,
                api_key_tokens_per_minute=4,
            )
            assert after_key_refund.allowed is True

            key_token_limited = await limiter.consume(
                team_id=key_token_team_id,
                requests_per_minute=10,
                tokens_per_minute=100,
                estimated_tokens=1,
                api_key_id="key-token",
                api_key_requests_per_minute=10,
                api_key_tokens_per_minute=4,
            )
            assert key_token_limited.allowed is False
            assert key_token_limited.limit_type == "key_tokens"

            team_bucket_still_available = await limiter.consume(
                team_id=key_token_team_id,
                requests_per_minute=10,
                tokens_per_minute=100,
                estimated_tokens=1,
            )
            assert team_bucket_still_available.allowed is True

            await limiter.refund_tokens(
                team_id=team_id,
                tokens=2,
                tokens_per_minute=10,
            )
            second = await limiter.consume(
                team_id=team_id,
                requests_per_minute=2,
                tokens_per_minute=10,
                estimated_tokens=6,
            )
            assert second.allowed is True

            request_limited = await limiter.consume(
                team_id=team_id,
                requests_per_minute=2,
                tokens_per_minute=10,
                estimated_tokens=1,
            )
            assert request_limited.allowed is False
            assert request_limited.limit_type == "requests"
        finally:
            await redis.delete(
                f"pytest:rate-limit:team:{team_id}",
                f"pytest:rate-limit:team:{other_team_id}",
                f"pytest:rate-limit:team:{key_token_team_id}",
            )
            await limiter.aclose()

    asyncio.run(scenario())



def test_shared_redis_quota_is_atomic_across_independent_limiter_instances() -> None:
    async def scenario() -> None:
        prefix = f"pytest-distributed-{uuid4().hex}"
        clients = [
            Redis.from_url(REDIS_TEST_URL, decode_responses=True)
            for _ in range(4)
        ]
        limiters = [
            RedisTokenBucketLimiter(client, key_prefix=prefix)
            for client in clients
        ]
        team_id = str(uuid4())
        key_only_team_id = str(uuid4())

        try:
            team_limited = await asyncio.gather(
                *(
                    limiters[index % len(limiters)].consume(
                        team_id=team_id,
                        requests_per_minute=17,
                        tokens_per_minute=1000,
                        estimated_tokens=1,
                        api_key_id=f"worker-key-{index % 3}",
                        api_key_requests_per_minute=10,
                        api_key_tokens_per_minute=500,
                    )
                    for index in range(120)
                )
            )
            assert sum(decision.allowed for decision in team_limited) == 17

            key_limited = await asyncio.gather(
                *(
                    limiters[index % len(limiters)].consume(
                        team_id=key_only_team_id,
                        requests_per_minute=30,
                        tokens_per_minute=1000,
                        estimated_tokens=1,
                        api_key_id="one-shared-key",
                        api_key_requests_per_minute=7,
                        api_key_tokens_per_minute=500,
                    )
                    for index in range(80)
                )
            )
            assert sum(decision.allowed for decision in key_limited) == 7
            assert all(
                decision.limit_type == "key_requests"
                for decision in key_limited
                if not decision.allowed
            )
        finally:
            await clients[0].delete(
                f"{prefix}:rate-limit:team:{team_id}",
                f"{prefix}:rate-limit:team:{key_only_team_id}",
            )
            await asyncio.gather(*(client.aclose() for client in clients))

    asyncio.run(scenario())
