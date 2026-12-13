"""Authenticated, rate-limited, budget-controlled chat-completion endpoint."""

import time

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.dependencies import get_chat_service, get_current_team, get_db_session
from app.billing.errors import BillingError
from app.billing.pricing import estimate_input_tokens
from app.billing.service import UsageBillingService
from app.providers.errors import ProviderConfigurationError
from app.rate_limiting.base import RateLimitDecision, RateLimiter
from app.schemas import ChatCompletionRequest, ChatCompletionResponse
from app.services.chat import ChatCompletionService, ProviderRoute
from app.tenancy.context import TeamContext


router = APIRouter(prefix="/v1", tags=["chat"])


def estimate_reserved_tokens(payload: ChatCompletionRequest, default_max_tokens: int) -> int:
    """Conservatively reserve UTF-8 prompt bytes plus the output token ceiling for RPM/TPM."""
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


def resolve_routes(
    payload: ChatCompletionRequest,
    service: ChatCompletionService,
) -> list[ProviderRoute]:
    """Resolve all configured route candidates before reserving a team's budget."""
    routes = service.resolve_routes(payload)
    if not routes:
        raise ProviderConfigurationError()
    return routes


@router.post("/chat/completions", response_model=ChatCompletionResponse)
async def create_chat_completion(
    payload: ChatCompletionRequest,
    request: Request,
    service: ChatCompletionService = Depends(get_chat_service),
    team: TeamContext = Depends(get_current_team),
    session: AsyncSession = Depends(get_db_session),
) -> ChatCompletionResponse:
    """Authenticate, enforce quotas/budgets, call a routed provider, and reconcile usage."""
    settings = request.app.state.settings
    limiter: RateLimiter = request.app.state.rate_limiter
    billing: UsageBillingService = request.app.state.billing_service
    metrics = request.app.state.gateway_metrics

    routes = resolve_routes(payload, service)
    primary_route = routes[0]
    effective_payload = payload.model_copy(
        update={
            "max_tokens": payload.max_tokens or settings.default_completion_max_tokens,
        }
    )

    rate_token_reservation = estimate_reserved_tokens(
        effective_payload,
        settings.default_completion_max_tokens,
    )
    decision = await limiter.consume(
        team_id=team.id,
        requests_per_minute=team.requests_per_minute,
        tokens_per_minute=team.tokens_per_minute,
        estimated_tokens=rate_token_reservation,
    )
    if not decision.allowed:
        metrics.record_rate_limit_rejection()
        raise rate_limit_exception(decision)

    estimated_input_tokens = estimate_input_tokens(effective_payload.messages)
    try:
        reservation = await billing.reserve(
            session,
            team_id=team.id,
            provider=primary_route.provider,
            model=primary_route.model,
            estimated_input_tokens=estimated_input_tokens,
            max_output_tokens=effective_payload.max_tokens or 0,
            routing_candidates=[(route.provider, route.model) for route in routes],
        )
    except BillingError as exc:
        if getattr(exc, "error_code", None) == "team_budget_exceeded":
            metrics.record_budget_rejection()
        await limiter.refund_tokens(
            team_id=team.id,
            tokens=rate_token_reservation,
            tokens_per_minute=team.tokens_per_minute,
        )
        raise
    except Exception:
        await limiter.refund_tokens(
            team_id=team.id,
            tokens=rate_token_reservation,
            tokens_per_minute=team.tokens_per_minute,
        )
        raise

    started_at = time.perf_counter()
    try:
        outcome = await service.complete_with_route(effective_payload)
    except Exception as exc:
        latency_ms = int((time.perf_counter() - started_at) * 1000)
        error_code = getattr(exc, "error_code", type(exc).__name__)
        try:
            await billing.settle_failure(
                session,
                reservation=reservation,
                error_code=error_code,
                latency_ms=latency_ms,
            )
        finally:
            await limiter.refund_tokens(
                team_id=team.id,
                tokens=rate_token_reservation,
                tokens_per_minute=team.tokens_per_minute,
            )
        raise

    latency_ms = int((time.perf_counter() - started_at) * 1000)
    response = outcome.response
    actual_cost = await billing.settle_success(
        session,
        reservation=reservation,
        prompt_tokens=response.usage.prompt_tokens,
        completion_tokens=response.usage.completion_tokens,
        latency_ms=latency_ms,
        provider=outcome.provider,
        model=outcome.model,
    )
    metrics.record_completion(
        provider=outcome.provider,
        prompt_tokens=response.usage.prompt_tokens,
        completion_tokens=response.usage.completion_tokens,
        actual_cost_usd=float(actual_cost),
    )

    actual_rate_tokens = response.usage.total_tokens
    unused_rate_reservation = max(0, rate_token_reservation - actual_rate_tokens)
    if unused_rate_reservation:
        await limiter.refund_tokens(
            team_id=team.id,
            tokens=unused_rate_reservation,
            tokens_per_minute=team.tokens_per_minute,
        )
    return response
