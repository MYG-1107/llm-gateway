"""Rate limiter interface and domain result types."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True,slots=True)
class RateLimitDecision:
    allowed: bool
    retry_after_seconds: int=0
    limit_type: str|None=None


class RateLimiter(Protocol):
    async def consume(
        self,*,team_id:str,requests_per_minute:int,tokens_per_minute:int,estimated_tokens:int,
        api_key_id:str|None=None,api_key_requests_per_minute:int|None=None,
        api_key_tokens_per_minute:int|None=None,
    )->RateLimitDecision:
        """Atomically enforce team aggregate and per-key quota."""

    async def refund_tokens(
        self,*,team_id:str,tokens:int,tokens_per_minute:int,api_key_id:str|None=None,
        api_key_tokens_per_minute:int|None=None,
    )->None:
        """Refund unused reservations at both quota levels."""

    async def ping(self)->bool: ...
    async def aclose(self)->None: ...
