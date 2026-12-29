"""Provider-neutral cache contract for normalized chat completions."""

from dataclasses import dataclass
from typing import Protocol

from app.schemas import ChatCompletionResponse


@dataclass(frozen=True, slots=True)
class CachedCompletion:
    """A cached response and the provider/model that originally served it."""

    provider: str
    response: ChatCompletionResponse


class ResponseCache(Protocol):
    """Shared team-scoped response-cache interface."""

    async def get(self, *, team_id: str, fingerprint: str) -> CachedCompletion | None: ...

    async def set(
        self,
        *,
        team_id: str,
        fingerprint: str,
        provider: str,
        response: ChatCompletionResponse,
    ) -> bool: ...
