"""Redis-backed provider circuit breakers with an in-memory test fallback."""

import asyncio
import logging
import time
from typing import Any

logger = logging.getLogger(__name__)


class CircuitBreakerRegistry:
    """Coordinate provider circuit state across workers when Redis is available.

    A Redis Lua script makes the half-open probe an atomic, single-worker lease.
    When constructed without Redis (for isolated tests), the same state machine
    is maintained in-process.
    """

    _CHECK_SCRIPT = """
    local state = redis.call('HGET', KEYS[1], 'state') or 'closed'
    local now = tonumber(ARGV[1])
    local open_until = tonumber(redis.call('HGET', KEYS[1], 'open_until') or '0')
    if state == 'open' then
        if now < open_until then
            return 0
        end
        redis.call('HSET', KEYS[1], 'state', 'half_open', 'probe', '0')
        state = 'half_open'
    end
    if state == 'half_open' then
        local probe = redis.call('HGET', KEYS[1], 'probe') or '0'
        if probe == '1' then
            return 0
        end
        redis.call('HSET', KEYS[1], 'probe', '1')
    end
    redis.call('EXPIRE', KEYS[1], 86400)
    return 1
    """

    _FAILURE_SCRIPT = """
    local state = redis.call('HGET', KEYS[1], 'state') or 'closed'
    local failures = tonumber(redis.call('HGET', KEYS[1], 'failures') or '0') + 1
    local threshold = tonumber(ARGV[1])
    local now = tonumber(ARGV[2])
    local recovery = tonumber(ARGV[3])
    if state == 'half_open' or failures >= threshold then
        redis.call('HSET', KEYS[1],
            'state', 'open',
            'failures', tostring(failures),
            'open_until', tostring(now + recovery),
            'probe', '0')
    else
        redis.call('HSET', KEYS[1], 'failures', tostring(failures), 'probe', '0')
    end
    redis.call('EXPIRE', KEYS[1], 86400)
    return failures
    """

    _SUCCESS_SCRIPT = """
    redis.call('HSET', KEYS[1],
        'state', 'closed',
        'failures', '0',
        'open_until', '0',
        'probe', '0')
    redis.call('EXPIRE', KEYS[1], 86400)
    return 1
    """

    _RELEASE_PROBE_SCRIPT = """
    local state = redis.call('HGET', KEYS[1], 'state') or 'closed'
    if state == 'half_open' then
        redis.call('HSET', KEYS[1], 'probe', '0')
    end
    return 1
    """

    def __init__(
        self,
        redis: Any | None = None,
        *,
        key_prefix: str = "llm-gateway",
        failure_threshold: int = 5,
        recovery_timeout_seconds: float = 30.0,
    ) -> None:
        self._redis = redis
        self._key_prefix = key_prefix
        self._failure_threshold = failure_threshold
        self._recovery_timeout_seconds = recovery_timeout_seconds
        self._lock = asyncio.Lock()
        self._memory: dict[str, dict[str, float | int | str | bool]] = {}

    def _key(self, provider: str) -> str:
        return f"{self._key_prefix}:resilience:circuit:{provider}"

    async def allow_request(self, provider: str) -> bool:
        """Allow normal traffic or one atomic half-open recovery probe."""
        now = time.time()
        if self._redis is not None:
            try:
                allowed = await self._redis.eval(
                    self._CHECK_SCRIPT, 1, self._key(provider), str(now)
                )
                return bool(allowed)
            except Exception:
                logger.exception("Circuit-breaker Redis check failed; allowing request.")
                return True

        async with self._lock:
            state = self._memory.setdefault(
                provider,
                {
                    "state": "closed",
                    "failures": 0,
                    "open_until": 0.0,
                    "probe": False,
                },
            )
            current_state = str(state["state"])
            if current_state == "open":
                if now < float(state["open_until"]):
                    return False
                state["state"] = "half_open"
                state["probe"] = False
                current_state = "half_open"
            if current_state == "half_open":
                if bool(state["probe"]):
                    return False
                state["probe"] = True
            return True

    async def record_failure(self, provider: str) -> None:
        """Count a transient provider failure and open the circuit at threshold."""
        now = time.time()
        if self._redis is not None:
            try:
                await self._redis.eval(
                    self._FAILURE_SCRIPT,
                    1,
                    self._key(provider),
                    str(self._failure_threshold),
                    str(now),
                    str(self._recovery_timeout_seconds),
                )
                return
            except Exception:
                logger.exception("Circuit-breaker Redis failure update failed.")
                return

        async with self._lock:
            state = self._memory.setdefault(
                provider,
                {
                    "state": "closed",
                    "failures": 0,
                    "open_until": 0.0,
                    "probe": False,
                },
            )
            failures = int(state["failures"]) + 1
            state["failures"] = failures
            if state["state"] == "half_open" or failures >= self._failure_threshold:
                state["state"] = "open"
                state["open_until"] = now + self._recovery_timeout_seconds
            state["probe"] = False

    async def record_success(self, provider: str) -> None:
        """Close a circuit after a successful normal call or half-open probe."""
        if self._redis is not None:
            try:
                await self._redis.eval(
                    self._SUCCESS_SCRIPT, 1, self._key(provider)
                )
                return
            except Exception:
                logger.exception("Circuit-breaker Redis success update failed.")
                return

        async with self._lock:
            self._memory[provider] = {
                "state": "closed",
                "failures": 0,
                "open_until": 0.0,
                "probe": False,
            }

    async def release_probe(self, provider: str) -> None:
        """Release a half-open probe after a non-transient request/configuration error."""
        if self._redis is not None:
            try:
                await self._redis.eval(
                    self._RELEASE_PROBE_SCRIPT, 1, self._key(provider)
                )
                return
            except Exception:
                logger.exception("Circuit-breaker probe release failed.")
                return

        async with self._lock:
            state = self._memory.get(provider)
            if state is not None and state["state"] == "half_open":
                state["probe"] = False

    async def snapshot(self, providers: list[str]) -> dict[str, dict[str, Any]]:
        """Return safe operational state without exposing provider credentials."""
        now = time.time()
        result: dict[str, dict[str, Any]] = {}
        for provider in providers:
            if self._redis is not None:
                try:
                    raw = await self._redis.hgetall(self._key(provider))
                    state = raw.get("state", "closed")
                    open_until = float(raw.get("open_until", 0) or 0)
                    if state == "open" and now >= open_until:
                        state = "half_open"
                    result[provider] = {
                        "state": state,
                        "failure_count": int(raw.get("failures", 0) or 0),
                        "open_until": open_until or None,
                    }
                    continue
                except Exception:
                    logger.exception("Circuit-breaker Redis snapshot failed.")
                    result[provider] = {
                        "state": "unknown",
                        "failure_count": None,
                        "open_until": None,
                    }
                    continue

            async with self._lock:
                state = self._memory.get(provider, {})
                current_state = str(state.get("state", "closed"))
                open_until = float(state.get("open_until", 0.0) or 0.0)
                if current_state == "open" and now >= open_until:
                    current_state = "half_open"
                result[provider] = {
                    "state": current_state,
                    "failure_count": int(state.get("failures", 0)),
                    "open_until": open_until or None,
                }
        return result
