"""Redis-backed, team-isolated cache for exact normalized chat-completion requests."""

import json

from pydantic import ValidationError
from redis.asyncio import Redis

from app.cache.response import CachedCompletion
from app.schemas import ChatCompletionResponse


class RedisResponseCache:
    """Store bounded response envelopes with Redis-managed TTL expiry."""

    def __init__(
        self,
        redis: Redis,
        *,
        key_prefix: str = "llm-gateway",
        ttl_seconds: int = 300,
        max_entry_bytes: int = 262144,
    ) -> None:
        self._redis = redis
        self._key_prefix = key_prefix
        self._ttl_seconds = ttl_seconds
        self._max_entry_bytes = max_entry_bytes

    def _key(self, team_id: str, fingerprint: str) -> str:
        return f"{self._key_prefix}:response-cache:team:{team_id}:{fingerprint}"

    async def get(self, *, team_id: str, fingerprint: str) -> CachedCompletion | None:
        key = self._key(team_id, fingerprint)
        raw = await self._redis.get(key)
        if raw is None:
            return None
        try:
            envelope = json.loads(raw)
            if not isinstance(envelope, dict):
                raise ValueError("Invalid cache envelope.")
            if envelope.get("version") != 1 or not isinstance(envelope.get("provider"), str):
                raise ValueError("Unsupported cache envelope.")
            response = ChatCompletionResponse.model_validate(envelope["response"])
            return CachedCompletion(provider=envelope["provider"], response=response)
        except (TypeError, ValueError, ValidationError, json.JSONDecodeError):
            # A corrupt or old entry must never become a gateway request failure.
            await self._redis.delete(key)
            return None

    async def set(
        self,
        *,
        team_id: str,
        fingerprint: str,
        provider: str,
        response: ChatCompletionResponse,
    ) -> bool:
        envelope = {
            "version": 1,
            "provider": provider,
            "response": response.model_dump(mode="json"),
        }
        serialized = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False)
        if len(serialized.encode("utf-8")) > self._max_entry_bytes:
            return False
        await self._redis.set(
            self._key(team_id, fingerprint),
            serialized,
            ex=self._ttl_seconds,
        )
        return True
