"""Atomic per-team request and token token-bucket limiter backed by Redis."""

import math

from redis.asyncio import Redis

from app.rate_limiting.base import RateLimitDecision


_CONSUME_SCRIPT = """
local now_parts = redis.call('TIME')
local now = tonumber(now_parts[1]) + tonumber(now_parts[2]) / 1000000

local request_limit = tonumber(ARGV[1])
local token_limit = tonumber(ARGV[2])
local requested_tokens = tonumber(ARGV[3])

local values = redis.call(
    'HMGET', KEYS[1],
    'request_tokens', 'request_updated',
    'token_tokens', 'token_updated'
)

local request_tokens = tonumber(values[1]) or request_limit
local request_updated = tonumber(values[2]) or now
local token_tokens = tonumber(values[3]) or token_limit
local token_updated = tonumber(values[4]) or now

request_tokens = math.min(
    request_limit,
    request_tokens + math.max(0, now - request_updated) * request_limit / 60
)
token_tokens = math.min(
    token_limit,
    token_tokens + math.max(0, now - token_updated) * token_limit / 60
)

if requested_tokens > token_limit then
    redis.call(
        'HSET', KEYS[1],
        'request_tokens', request_tokens,
        'request_updated', now,
        'token_tokens', token_tokens,
        'token_updated', now
    )
    redis.call('EXPIRE', KEYS[1], 180)
    return {0, 60, 'token_reservation_exceeds_window'}
end

if request_tokens < 1 then
    local retry_after = math.ceil((1 - request_tokens) * 60 / request_limit)
    return {0, math.max(1, retry_after), 'requests'}
end

if token_tokens < requested_tokens then
    local retry_after = math.ceil(
        (requested_tokens - token_tokens) * 60 / token_limit
    )
    return {0, math.max(1, retry_after), 'tokens'}
end

request_tokens = request_tokens - 1
token_tokens = token_tokens - requested_tokens

redis.call(
    'HSET', KEYS[1],
    'request_tokens', request_tokens,
    'request_updated', now,
    'token_tokens', token_tokens,
    'token_updated', now
)
redis.call('EXPIRE', KEYS[1], 180)

return {1, 0, 'allowed'}
"""

_REFUND_SCRIPT = """
local now_parts = redis.call('TIME')
local now = tonumber(now_parts[1]) + tonumber(now_parts[2]) / 1000000

local token_limit = tonumber(ARGV[1])
local refund = tonumber(ARGV[2])
local values = redis.call('HMGET', KEYS[1], 'token_tokens', 'token_updated')
local token_tokens = tonumber(values[1]) or token_limit
local token_updated = tonumber(values[2]) or now

token_tokens = math.min(
    token_limit,
    token_tokens + math.max(0, now - token_updated) * token_limit / 60
)
token_tokens = math.min(token_limit, token_tokens + refund)

redis.call(
    'HSET', KEYS[1],
    'token_tokens', token_tokens,
    'token_updated', now
)
redis.call('EXPIRE', KEYS[1], 180)
return 1
"""


class RedisTokenBucketLimiter:
    """Use a single Redis Lua transaction to enforce two per-team buckets."""

    def __init__(self, redis: Redis, key_prefix: str = "llm-gateway") -> None:
        self._redis = redis
        self._key_prefix = key_prefix

    def _key(self, team_id: str) -> str:
        return f"{self._key_prefix}:rate-limit:team:{team_id}"

    async def consume(
        self,
        *,
        team_id: str,
        requests_per_minute: int,
        tokens_per_minute: int,
        estimated_tokens: int,
    ) -> RateLimitDecision:
        result = await self._redis.eval(
            _CONSUME_SCRIPT,
            1,
            self._key(team_id),
            requests_per_minute,
            tokens_per_minute,
            estimated_tokens,
        )
        allowed, retry_after, limit_type = result
        return RateLimitDecision(
            allowed=bool(int(allowed)),
            retry_after_seconds=int(retry_after),
            limit_type=str(limit_type),
        )

    async def refund_tokens(
        self,
        *,
        team_id: str,
        tokens: int,
        tokens_per_minute: int,
    ) -> None:
        if tokens <= 0:
            return
        await self._redis.eval(
            _REFUND_SCRIPT,
            1,
            self._key(team_id),
            tokens_per_minute,
            tokens,
        )

    async def ping(self) -> bool:
        return bool(await self._redis.ping())

    async def aclose(self) -> None:
        await self._redis.aclose()
