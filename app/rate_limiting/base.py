"""Rate limiter interface and domain result types."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    retry_after_seconds: int = 0
    limit_type: str | None = None


class RateLimiter(Protocol):
    async def consume(
        self,
        *,
        team_id: str,
        requests_per_minute: int,
        tokens_per_minute: int,
        estimated_tokens: int,
    ) -> RateLimitDecision:
        """Atomically reserve one request and its estimated token allowance."""

    async def refund_tokens(
        self,
        *,
        team_id: str,
        tokens: int,
        tokens_per_minute: int,
    ) -> None:
        """Refund unused reserved tokens after an upstream response or failure."""

    async def ping(self) -> bool:
        """Check Redis connectivity."""

    async def aclose(self) -> None:
        """Close the underlying Redis connection pool."""
