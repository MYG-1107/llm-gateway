"""Authenticated, rate-limited chat-completion endpoint."""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.api.v1.dependencies import get_chat_service, get_current_team
from app.rate_limiting.base import RateLimitDecision, RateLimiter
from app.schemas import ChatCompletionRequest, ChatCompletionResponse
from app.services.chat import ChatCompletionService
from app.tenancy.context import TeamContext

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["chat"])


def estimate_reserved_tokens(payload: ChatCompletionRequest, default_max_tokens: int) -> int:
    """Conservatively reserve prompt UTF-8 bytes plus the completion token ceiling."""
    prompt_bytes = sum(len(message.content.encode("utf-8")) for message in payload.messages)
    message_overhead = 4 * len(payload.messages)
    return max(1, prompt_bytes + message_overhead + (payload.max_tokens or default_max_tokens))


def rate_limit_exception(decision: RateLimitDecision) -> HTTPException:
    limit_type = decision.limit_type or "team quota"
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail={
            "error": "rate_limit_exceeded",
            "limit": limit_type,
            "message": "The team's per-minute gateway quota has been exceeded.",
        },
        headers={"Retry-After": str(max(1, decision.retry_after_seconds))},
    )


@router.post("/chat/completions", response_model=ChatCompletionResponse)
async def create_chat_completion(
    payload: ChatCompletionRequest,
    request: Request,
    service: ChatCompletionService = Depends(get_chat_service),
    team: TeamContext = Depends(get_current_team),
) -> ChatCompletionResponse:
    """Authenticate, reserve team quota, and delegate to the selected provider."""
    settings = request.app.state.settings
    limiter: RateLimiter = request.app.state.rate_limiter
    effective_payload = payload.model_copy(
        update={
            "max_tokens": payload.max_tokens or settings.default_completion_max_tokens
        }
    )
    estimated_tokens = estimate_reserved_tokens(
        effective_payload,
        settings.default_completion_max_tokens,
    )
    decision = await limiter.consume(
        team_id=team.id,
        requests_per_minute=team.requests_per_minute,
        tokens_per_minute=team.tokens_per_minute,
        estimated_tokens=estimated_tokens,
    )
    if not decision.allowed:
        raise rate_limit_exception(decision)

    try:
        response = await service.complete(effective_payload)
    except Exception:
        # Failed upstream calls still count as requests, but their reserved token allowance
        # is released so a provider outage does not drain the team's token bucket.
        await limiter.refund_tokens(
            team_id=team.id,
            tokens=estimated_tokens,
            tokens_per_minute=team.tokens_per_minute,
        )
        raise

    actual_tokens = response.usage.total_tokens
    unused_reservation = max(0, estimated_tokens - actual_tokens)
    if unused_reservation:
        await limiter.refund_tokens(
            team_id=team.id,
            tokens=unused_reservation,
            tokens_per_minute=team.tokens_per_minute,
        )
    return response
