"""Shared, expiring provider-routing observations.

Redis coordinates EWMA latency and transient-failure observations across gateway workers.
A bounded in-memory copy keeps a worker operational when Redis is temporarily unavailable.
"""

import asyncio
import hashlib
import logging
import time
from typing import Any

logger = logging.getLogger(__name__)


class RoutingTelemetry:
    """Record and read shared provider/model performance observations."""

    _RECORD_SUCCESS_SCRIPT = """
    local latency_alpha = tonumber(ARGV[1])
    local failure_alpha = tonumber(ARGV[2])
    local sample = tonumber(ARGV[3])
    local previous_latency = tonumber(redis.call('HGET', KEYS[1], 'latency_ewma_ms') or '')
    local latency = sample
    if previous_latency then
        latency = latency_alpha * sample + (1 - latency_alpha) * previous_latency
    end
    local previous_failure = tonumber(redis.call('HGET', KEYS[1], 'failure_rate') or '')
    local failure_rate = 0
    if previous_failure then
        failure_rate = (1 - failure_alpha) * previous_failure
    end
    redis.call('HSET', KEYS[1],
        'latency_ewma_ms', tostring(latency),
        'failure_rate', tostring(failure_rate),
        'updated_at', ARGV[4],
        'last_success_at', ARGV[4])
    redis.call('HINCRBY', KEYS[1], 'attempts', 1)
    redis.call('HINCRBY', KEYS[1], 'successes', 1)
    redis.call('HINCRBY', KEYS[1], 'latency_samples', 1)
    redis.call('EXPIRE', KEYS[1], ARGV[5])
    return 1
    """

    _RECORD_FAILURE_SCRIPT = """
    local failure_alpha = tonumber(ARGV[1])
    local previous_failure = tonumber(redis.call('HGET', KEYS[1], 'failure_rate') or '')
    local failure_rate = 1
    if previous_failure then
        failure_rate = failure_alpha + (1 - failure_alpha) * previous_failure
    end
    redis.call('HSET', KEYS[1],
        'failure_rate', tostring(failure_rate),
        'updated_at', ARGV[2],
        'last_failure_at', ARGV[2])
    redis.call('HINCRBY', KEYS[1], 'attempts', 1)
    redis.call('HINCRBY', KEYS[1], 'failures', 1)
    redis.call('EXPIRE', KEYS[1], ARGV[3])
    return 1
    """

    def __init__(
        self,
        redis: Any | None = None,
        *,
        key_prefix: str = "llm-gateway",
        latency_ewma_alpha: float = 0.2,
        failure_ewma_alpha: float = 0.2,
        observation_ttl_seconds: int = 3600,
    ) -> None:
        if not 0 < latency_ewma_alpha <= 1:
            raise ValueError("latency_ewma_alpha must be in the interval (0, 1].")
        if not 0 < failure_ewma_alpha <= 1:
            raise ValueError("failure_ewma_alpha must be in the interval (0, 1].")
        if observation_ttl_seconds < 1:
            raise ValueError("observation_ttl_seconds must be positive.")
        self._redis = redis
        self.storage_scope = (
            "redis_shared_with_worker_local_fallback" if redis is not None else "worker_local_only"
        )
        self._key_prefix = key_prefix
        self._latency_alpha = latency_ewma_alpha
        self._failure_alpha = failure_ewma_alpha
        self._ttl = observation_ttl_seconds
        self.observation_ttl_seconds = observation_ttl_seconds
        self._lock = asyncio.Lock()
        self._memory: dict[tuple[str, str], dict[str, float | int]] = {}

    def _identity(self, provider: str, model: str) -> tuple[str, str]:
        return provider, model

    def _key(self, provider: str, model: str) -> str:
        # Model names may be caller supplied; hash them so they cannot shape Redis keys.
        digest = hashlib.sha256(f"{provider}\0{model}".encode("utf-8")).hexdigest()
        return f"{self._key_prefix}:routing:observation:{digest}"

    @staticmethod
    def _decode(value: Any) -> str:
        return value.decode("utf-8") if isinstance(value, bytes) else str(value)

    def _update_memory(
        self,
        provider: str,
        model: str,
        *,
        latency_ms: float | None,
        success: bool,
        now: float,
    ) -> None:
        identity = self._identity(provider, model)
        existing = self._memory.get(identity)
        if existing is not None and now - float(existing.get("updated_at", 0)) > self._ttl:
            self._memory.pop(identity, None)

        if identity not in self._memory and len(self._memory) >= 2048:
            expired = [
                key
                for key, value in self._memory.items()
                if now - float(value.get("updated_at", 0)) > self._ttl
            ]
            for key in expired:
                self._memory.pop(key, None)
            if len(self._memory) >= 2048:
                oldest = min(
                    self._memory,
                    key=lambda key: float(self._memory[key].get("updated_at", 0)),
                )
                self._memory.pop(oldest, None)

        entry = self._memory.setdefault(
            identity,
            {
                "attempts": 0,
                "successes": 0,
                "failures": 0,
                "latency_samples": 0,
                "failure_rate": 0.0,
            },
        )
        previous_rate = float(entry["failure_rate"])
        previous_attempts = int(entry["attempts"])
        if previous_attempts == 0:
            entry["failure_rate"] = 0.0 if success else 1.0
        else:
            entry["failure_rate"] = (
                (1 - self._failure_alpha) * previous_rate
                if success
                else self._failure_alpha + (1 - self._failure_alpha) * previous_rate
            )
        entry["attempts"] = previous_attempts + 1
        if success:
            entry["successes"] = int(entry["successes"]) + 1
            entry["latency_samples"] = int(entry["latency_samples"]) + 1
            if latency_ms is not None:
                previous_latency = entry.get("latency_ewma_ms")
                entry["latency_ewma_ms"] = (
                    latency_ms
                    if previous_latency is None
                    else self._latency_alpha * latency_ms
                    + (1 - self._latency_alpha) * float(previous_latency)
                )
            entry["last_success_at"] = now
        else:
            entry["failures"] = int(entry["failures"]) + 1
            entry["last_failure_at"] = now
        entry["updated_at"] = now

    async def record_success(
        self,
        provider: str,
        model: str,
        duration_seconds: float,
    ) -> None:
        """Record successful latency and decay the route's failure-rate EWMA."""
        now = time.time()
        latency_ms = max(0.0, duration_seconds * 1000)
        if self._redis is not None:
            try:
                await self._redis.eval(
                    self._RECORD_SUCCESS_SCRIPT,
                    1,
                    self._key(provider, model),
                    str(self._latency_alpha),
                    str(self._failure_alpha),
                    str(latency_ms),
                    str(now),
                    str(self._ttl),
                )
            except Exception:
                logger.warning("Redis routing-observation write failed; retaining local data.")
        async with self._lock:
            self._update_memory(
                provider,
                model,
                latency_ms=latency_ms,
                success=True,
                now=now,
            )

    async def record_failure(self, provider: str, model: str) -> None:
        """Record a transient provider failure without treating it as a latency sample."""
        now = time.time()
        if self._redis is not None:
            try:
                await self._redis.eval(
                    self._RECORD_FAILURE_SCRIPT,
                    1,
                    self._key(provider, model),
                    str(self._failure_alpha),
                    str(now),
                    str(self._ttl),
                )
            except Exception:
                logger.warning("Redis routing-observation write failed; retaining local data.")
        async with self._lock:
            self._update_memory(
                provider,
                model,
                latency_ms=None,
                success=False,
                now=now,
            )

    def _normalise(self, raw: dict[str, Any], now: float) -> dict[str, float | int] | None:
        if not raw:
            return None
        values = {self._decode(key): self._decode(value) for key, value in raw.items()}
        updated_at = float(values.get("updated_at", 0) or 0)
        age = max(0.0, now - updated_at)
        if updated_at <= 0 or age > self._ttl:
            return None
        result: dict[str, float | int] = {
            "attempts": int(values.get("attempts", 0)),
            "successes": int(values.get("successes", 0)),
            "failures": int(values.get("failures", 0)),
            "latency_samples": int(values.get("latency_samples", 0)),
            "failure_rate": min(1.0, max(0.0, float(values.get("failure_rate", 0)))),
            "updated_at": updated_at,
            "age_seconds": age,
        }
        if "latency_ewma_ms" in values:
            result["latency_ewma_ms"] = max(0.0, float(values["latency_ewma_ms"]))
        if "last_success_at" in values:
            result["last_success_at"] = float(values["last_success_at"])
        if "last_failure_at" in values:
            result["last_failure_at"] = float(values["last_failure_at"])
        return result

    async def snapshot(self, provider: str, model: str) -> dict[str, float | int] | None:
        """Return a fresh observation, preferring the shared Redis copy."""
        now = time.time()
        remote: dict[str, float | int] | None = None
        if self._redis is not None:
            try:
                remote = self._normalise(
                    await self._redis.hgetall(self._key(provider, model)),
                    now,
                )
            except Exception:
                logger.warning("Redis routing-observation read failed; using local data.")
        async with self._lock:
            local_raw = self._memory.get(self._identity(provider, model), {})
            local = self._normalise(local_raw, now)
        if remote is None:
            return local
        if local is not None and float(local["updated_at"]) > float(remote["updated_at"]):
            return local
        return remote

    async def snapshot_many(
        self,
        routes: list[tuple[str, str]],
    ) -> dict[tuple[str, str], dict[str, float | int]]:
        """Read route observations concurrently and omit candidates with no fresh data."""
        identities = list(dict.fromkeys(routes))
        observations = await asyncio.gather(
            *(self.snapshot(provider, model) for provider, model in identities)
        )
        return {
            identity: observation
            for identity, observation in zip(identities, observations, strict=True)
            if observation is not None
        }
