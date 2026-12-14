"""Atomic team-wide and per-API-key request/token buckets backed by Redis."""

from redis.asyncio import Redis

from app.rate_limiting.base import RateLimitDecision


# Team and key counters share a team hash, keeping the Lua operation in one Redis Cluster slot.
_CONSUME_SCRIPT = """
local now_parts = redis.call('TIME')
local now = tonumber(now_parts[1]) + tonumber(now_parts[2]) / 1000000
local team_rpm = tonumber(ARGV[1])
local team_tpm = tonumber(ARGV[2])
local requested = tonumber(ARGV[3])
local key_id = ARGV[4]
local key_rpm = tonumber(ARGV[5]) or team_rpm
local key_tpm = tonumber(ARGV[6]) or team_tpm

local function read_bucket(prefix, rpm, tpm)
    local values = redis.call(
        'HMGET', KEYS[1],
        prefix .. 'request_tokens', prefix .. 'request_updated',
        prefix .. 'token_tokens', prefix .. 'token_updated'
    )
    local request_tokens = tonumber(values[1]) or rpm
    local request_updated = tonumber(values[2]) or now
    local token_tokens = tonumber(values[3]) or tpm
    local token_updated = tonumber(values[4]) or now
    request_tokens = math.min(
        rpm, request_tokens + math.max(0, now - request_updated) * rpm / 60
    )
    token_tokens = math.min(
        tpm, token_tokens + math.max(0, now - token_updated) * tpm / 60
    )
    return request_tokens, token_tokens
end

local function write_bucket(prefix, request_tokens, token_tokens)
    redis.call(
        'HSET', KEYS[1],
        prefix .. 'request_tokens', request_tokens,
        prefix .. 'request_updated', now,
        prefix .. 'token_tokens', token_tokens,
        prefix .. 'token_updated', now
    )
end

local team_requests, team_tokens = read_bucket('', team_rpm, team_tpm)
local key_prefix = ''
local key_requests = team_requests
local key_tokens = team_tokens

if key_id ~= '' then
    key_prefix = 'key:' .. key_id .. ':'
    key_requests, key_tokens = read_bucket(key_prefix, key_rpm, key_tpm)
end

if requested > team_tpm then
    return {0, 60, 'token_reservation_exceeds_window'}
end
if requested > key_tpm then
    return {0, 60, 'token_reservation_exceeds_key_window'}
end
if team_requests < 1 then
    local retry_after = math.ceil((1 - team_requests) * 60 / team_rpm)
    return {0, math.max(1, retry_after), 'requests'}
end
if key_id ~= '' and key_requests < 1 then
    local retry_after = math.ceil((1 - key_requests) * 60 / key_rpm)
    return {0, math.max(1, retry_after), 'key_requests'}
end
if team_tokens < requested then
    local retry_after = math.ceil((requested - team_tokens) * 60 / team_tpm)
    return {0, math.max(1, retry_after), 'tokens'}
end
if key_id ~= '' and key_tokens < requested then
    local retry_after = math.ceil((requested - key_tokens) * 60 / key_tpm)
    return {0, math.max(1, retry_after), 'key_tokens'}
end

write_bucket('', team_requests - 1, team_tokens - requested)
if key_id ~= '' then
    write_bucket(key_prefix, key_requests - 1, key_tokens - requested)
end
redis.call('EXPIRE', KEYS[1], 180)
return {1, 0, 'allowed'}
"""

_REFUND_SCRIPT = """
local now_parts = redis.call('TIME')
local now = tonumber(now_parts[1]) + tonumber(now_parts[2]) / 1000000
local team_tpm = tonumber(ARGV[1])
local refund = tonumber(ARGV[2])
local key_id = ARGV[3]
local key_tpm = tonumber(ARGV[4]) or team_tpm

local function refund_bucket(prefix, token_limit)
    local values = redis.call(
        'HMGET', KEYS[1], prefix .. 'token_tokens', prefix .. 'token_updated'
    )
    local tokens = tonumber(values[1]) or token_limit
    local updated = tonumber(values[2]) or now
    tokens = math.min(
        token_limit, tokens + math.max(0, now - updated) * token_limit / 60
    )
    tokens = math.min(token_limit, tokens + refund)
    redis.call(
        'HSET', KEYS[1],
        prefix .. 'token_tokens', tokens,
        prefix .. 'token_updated', now
    )
end

refund_bucket('', team_tpm)
if key_id ~= '' then
    refund_bucket('key:' .. key_id .. ':', key_tpm)
end
redis.call('EXPIRE', KEYS[1], 180)
return 1
"""


class RedisTokenBucketLimiter:
    """Enforce aggregate team quotas and per-key quotas atomically in Redis."""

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
        api_key_id: str | None = None,
        api_key_requests_per_minute: int | None = None,
        api_key_tokens_per_minute: int | None = None,
    ) -> RateLimitDecision:
        result = await self._redis.eval(
            _CONSUME_SCRIPT,
            1,
            self._key(team_id),
            requests_per_minute,
            tokens_per_minute,
            estimated_tokens,
            api_key_id or "",
            api_key_requests_per_minute or requests_per_minute,
            api_key_tokens_per_minute or tokens_per_minute,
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
        api_key_id: str | None = None,
        api_key_tokens_per_minute: int | None = None,
    ) -> None:
        if tokens <= 0:
            return
        await self._redis.eval(
            _REFUND_SCRIPT,
            1,
            self._key(team_id),
            tokens_per_minute,
            tokens,
            api_key_id or "",
            api_key_tokens_per_minute or tokens_per_minute,
        )

    async def ping(self) -> bool:
        return bool(await self._redis.ping())

    async def aclose(self) -> None:
        await self._redis.aclose()
