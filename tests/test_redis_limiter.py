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
