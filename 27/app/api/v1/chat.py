"""Authenticated, rate-limited, budget-controlled chat-completion endpoint."""

import asyncio
import hashlib
import json
import time
from uuid import uuid4
from decimal import Decimal

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.dependencies import get_chat_service, get_current_team, get_db_session
from app.billing.errors import BillingError
from app.billing.models import ModelPolicy, ModelPricing
from app.billing.pricing import calculate_cost, estimate_input_tokens
from app.billing.service import UsageBillingService
from app.providers.errors import ProviderConfigurationError
from app.rate_limiting.base import RateLimitDecision, RateLimiter
from app.schemas import ChatCompletionRequest, ChatCompletionResponse
from app.services.chat import ChatCompletionService, ProviderRoute
from app.tenancy.context import TeamContext


router = APIRouter(prefix="/v1", tags=["chat"])


def validate_idempotency_key(value: str) -> str:
    """Accept a bounded visible-ASCII key without persisting its plaintext value."""
    if (
        not value
        or len(value) > 255
        or not value.isascii()
        or any(ord(character) < 33 or ord(character) > 126 for character in value)
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "invalid_idempotency_key",
                "message": "Idempotency-Key must contain 1–255 visible ASCII characters.",
            },
        )
    return value


def hash_idempotency_key(value: str) -> str:
    """Hash the caller key before it is stored in the usage database."""
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def fingerprint_request(payload: ChatCompletionRequest) -> str:
    """Hash canonical validated request JSON to detect key reuse with changed input."""
    canonical = json.dumps(
        payload.model_dump(mode="json", exclude_none=True),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def fingerprint_response_cache(
    payload: ChatCompletionRequest,
    *,
    team_id: str,
    routes: list[ProviderRoute],
    routing_strategy: str,
) -> str:
    """Hash the exact normalized request and ordered route candidates for team-local reuse."""
    canonical = json.dumps(
        {
            "cache_version": 1,
            "team_id": team_id,
            "routing_strategy": routing_strategy,
            "routes": [
                {"provider": route.provider, "model": route.model}
                for route in routes
            ],
            "request": payload.model_dump(mode="json", exclude_none=True),
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def response_has_tool_calls(response: ChatCompletionResponse) -> bool:
    """Never cache a response that hands execution to a caller-defined tool."""
    return any(
        choice.finish_reason == "tool_calls" or choice.message.tool_calls
        for choice in response.choices
    )


def estimate_response_format_bytes(payload: ChatCompletionRequest) -> int:
    """Estimate the serialized structured-output schema included in the provider prompt."""
    if payload.response_format is None:
        return 0
    serialized = json.dumps(
        payload.response_format.model_dump(by_alias=True, exclude_none=True),
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return len(serialized.encode("utf-8"))


def estimate_tool_bytes(payload: ChatCompletionRequest) -> int:
    """Count function definitions and selection metadata in pre-call admission estimates."""
    if payload.tools is None and payload.tool_choice is None:
        return 0
    tool_payload: dict = {}
    if payload.tools is not None:
        tool_payload["tools"] = [
            tool.model_dump(exclude_none=True) for tool in payload.tools
        ]
    if payload.tool_choice is not None:
        tool_payload["tool_choice"] = (
            payload.tool_choice
            if isinstance(payload.tool_choice, str)
            else payload.tool_choice.model_dump(exclude_none=True)
        )
    serialized = json.dumps(
        tool_payload,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return len(serialized.encode("utf-8"))


def estimate_prompt_metadata_bytes(payload: ChatCompletionRequest) -> int:
    """Count structured-output and function-tool schemas sent alongside chat history."""
    return estimate_response_format_bytes(payload) + estimate_tool_bytes(payload)


def estimate_reserved_tokens(payload: ChatCompletionRequest, default_max_tokens: int) -> int:
    """Reserve prompt/schema/tool bytes plus the output-token ceiling for RPM/TPM."""
    estimated_input = estimate_input_tokens(
        payload.messages,
        additional_prompt_bytes=estimate_prompt_metadata_bytes(payload),
    )
    return estimated_input + (payload.max_tokens or default_max_tokens)


def rate_limit_exception(decision: RateLimitDecision) -> HTTPException:
    limit_type = decision.limit_type or "team quota"
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail={
            "error": "rate_limit_exceeded",
            "limit": limit_type,
            "message": "The applicable team or API-key per-minute quota has been exceeded.",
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


async def estimate_route_costs(
    session: AsyncSession,
    routes: list[ProviderRoute],
    *,
    estimated_input_tokens: int,
    max_output_tokens: int,
) -> dict[tuple[str, str], Decimal]:
    """Estimate candidate costs from active prices for this request's token envelope."""
    predicates = [
        (ModelPricing.provider == route.provider) & (ModelPricing.model == route.model)
        for route in routes
    ]
    if not predicates:
        return {}
    rows = await session.scalars(
        select(ModelPricing).where(
            ModelPricing.is_active.is_(True),
            or_(*predicates),
        )
    )
    return {
        (row.provider, row.model): calculate_cost(
            prompt_tokens=estimated_input_tokens,
            completion_tokens=max_output_tokens,
            input_price_per_million_usd=Decimal(row.input_price_per_million_usd),
            output_price_per_million_usd=Decimal(row.output_price_per_million_usd),
        )
        for row in rows
    }


@router.post("/chat/completions", response_model=None)
async def create_chat_completion(
    payload: ChatCompletionRequest,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    service: ChatCompletionService = Depends(get_chat_service),
    team: TeamContext = Depends(get_current_team),
    session: AsyncSession = Depends(get_db_session),
) -> ChatCompletionResponse | StreamingResponse:
    """Authenticate, enforce quotas/budgets, call a routed provider, and reconcile usage."""
    settings = request.app.state.settings
    limiter: RateLimiter = request.app.state.rate_limiter
    billing: UsageBillingService = request.app.state.billing_service
    metrics = request.app.state.gateway_metrics
    response_headers = response.headers
    response_headers.setdefault("Cache-Control", "private, no-store")

    effective_payload = payload.model_copy(
        update={
            "max_tokens": payload.max_tokens or settings.default_completion_max_tokens,
        }
    )

    requires_tool_calling = bool(
        effective_payload.tools
        or effective_payload.tool_choice is not None
        or any(
            message.role == "tool" or message.tool_calls
            for message in effective_payload.messages
        )
    )
    requires_structured_outputs = effective_payload.response_format is not None
    required_scopes = {"chat:completions"}
    if effective_payload.stream:
        required_scopes.add("chat:stream")
    if requires_tool_calling:
        required_scopes.add("chat:tools")
    if requires_structured_outputs:
        required_scopes.add("chat:structured_outputs")
    missing_scopes = sorted(required_scopes - set(team.api_key_scopes))
    if missing_scopes:
        raise HTTPException(status_code=403, detail={
            "error": "api_key_scope_missing", "missing_scopes": missing_scopes,
            "message": "This API key is not authorized for the requested chat capability.",
        })
    if effective_payload.stream and not team.allow_streaming:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": "team_feature_disabled",
                "feature": "streaming",
                "message": "Streaming is disabled for this team.",
            },
        )
    if requires_tool_calling and not team.allow_tool_calling:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": "team_feature_disabled",
                "feature": "tool_calling",
                "message": "Tool calling is disabled for this team.",
            },
        )
    if requires_structured_outputs and not team.allow_structured_outputs:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": "team_feature_disabled",
                "feature": "structured_outputs",
                "message": "Structured outputs are disabled for this team.",
            },
        )

    estimated_input_tokens = estimate_input_tokens(
        effective_payload.messages,
        additional_prompt_bytes=estimate_prompt_metadata_bytes(effective_payload),
    )
    requested_completion_tokens = effective_payload.max_tokens or 0
    if (
        team.max_prompt_tokens is not None
        and estimated_input_tokens > team.max_prompt_tokens
    ) or (
        team.max_completion_tokens is not None
        and requested_completion_tokens > team.max_completion_tokens
    ) or (
        team.max_context_tokens is not None
        and estimated_input_tokens + requested_completion_tokens > team.max_context_tokens
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "error": "team_request_limit_exceeded",
                "message": (
                    "The estimated prompt, completion, or combined context exceeds "
                    "this team's configured token limits."
                ),
                "estimated_prompt_tokens": estimated_input_tokens,
                "requested_completion_tokens": requested_completion_tokens,
            },
        )

    idempotency_key_hash: str | None = None
    request_fingerprint: str | None = None
    if idempotency_key is not None:
        if effective_payload.stream:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "error": "idempotency_not_supported_for_streaming",
                    "message": (
                        "Idempotency-Key is supported for non-streaming chat completions only."
                    ),
                },
            )
        validated_key = validate_idempotency_key(idempotency_key)
        idempotency_key_hash = hash_idempotency_key(validated_key)
        request_fingerprint = fingerprint_request(effective_payload)
        replay = await billing.lookup_idempotency(
            session,
            team_id=team.id,
            key_hash=idempotency_key_hash,
            request_fingerprint=request_fingerprint,
            requires_tool_calling=requires_tool_calling,
            requires_structured_outputs=requires_structured_outputs,
            requires_streaming=effective_payload.stream,
            estimated_input_tokens=estimated_input_tokens,
            max_output_tokens=requested_completion_tokens,
        )
        if replay is not None:
            response.headers["Idempotency-Replayed"] = "true"
            return replay

    routes = resolve_routes(payload, service)

    # Explicitly requested choices fail clearly when forbidden. For implicit
    # routing, remove disallowed primary/fallback candidates before pricing,
    # route ordering, reservation, and response-cache fingerprinting.
    explicit_provider_denied = (
        payload.provider is not None
        and team.allowed_providers is not None
        and payload.provider not in team.allowed_providers
    )
    explicit_model_denied = (
        payload.model is not None
        and team.allowed_models is not None
        and payload.model not in team.allowed_models
    )
    if explicit_provider_denied or explicit_model_denied:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": "team_provider_policy_violation",
                "message": "The requested provider or model is not permitted for this team.",
            },
        )

    routes = [
        route for route in routes
        if (team.allowed_providers is None or route.provider in team.allowed_providers)
        and (team.allowed_models is None or route.model in team.allowed_models)
    ]
    if not routes:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": "team_provider_policy_violation",
                "message": "No configured provider/model route is permitted for this team.",
            },
        )

    # Apply explicit model policies to every primary and fallback candidate.
    route_predicates = [
        (ModelPolicy.provider == route.provider) & (ModelPolicy.model == route.model)
        for route in routes
    ]
    policy_rows = await session.scalars(
        select(ModelPolicy).where(or_(*route_predicates))
    )
    policy_by_route = {
        (policy.provider, policy.model): policy for policy in policy_rows
    }
    eligible_routes = []
    policy_failures: set[str] = set()
    for route in routes:
        policy = policy_by_route.get((route.provider, route.model))
        if policy is None:
            eligible_routes.append(route)
            continue
        if not policy.is_enabled:
            policy_failures.add("disabled")
            continue
        if (
            (policy.max_prompt_tokens is not None
             and estimated_input_tokens > policy.max_prompt_tokens)
            or (policy.max_completion_tokens is not None
                and requested_completion_tokens > policy.max_completion_tokens)
            or (policy.max_context_tokens is not None
                and estimated_input_tokens + requested_completion_tokens
                > policy.max_context_tokens)
        ):
            policy_failures.add("token_limit")
            continue
        if (
            (effective_payload.stream and not policy.supports_streaming)
            or (requires_tool_calling and not policy.supports_tool_calling)
            or (
                requires_structured_outputs
                and not policy.supports_structured_outputs
            )
        ):
            policy_failures.add("feature")
            continue
        eligible_routes.append(route)

    routes = eligible_routes
    if not routes:
        if "disabled" in policy_failures:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "error": "model_disabled",
                    "message": "The requested provider/model is disabled by gateway policy.",
                },
            )
        if "token_limit" in policy_failures:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "error": "model_request_limit_exceeded",
                    "message": "The request exceeds the configured limits for the available model.",
                    "estimated_prompt_tokens": estimated_input_tokens,
                    "requested_completion_tokens": requested_completion_tokens,
                },
            )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": "model_feature_not_supported",
                "message": "No permitted model route supports all requested features.",
            },
        )

    route_costs = None
    if settings.routing_strategy == "lowest_cost":
        route_costs = await estimate_route_costs(
            session,
            routes,
            estimated_input_tokens=estimated_input_tokens,
            max_output_tokens=effective_payload.max_tokens or 0,
        )
    routes = await service.order_routes(routes, route_costs=route_costs)

    cache_service = (
        getattr(request.app.state, "response_cache", None)
        if team.allow_response_cache
        else None
    )
    cache_eligible = (
        not effective_payload.stream
        and idempotency_key_hash is None
        and effective_payload.temperature == 0
        and effective_payload.tools is None
        and effective_payload.tool_choice is None
        and all(
            message.role != "tool" and not message.tool_calls
            for message in effective_payload.messages
        )
    )
    cache_bypass_directives = {
        directive.strip().split("=", 1)[0].lower()
        for directive in request.headers.get("cache-control", "").split(",")
        if directive.strip()
    }
    cache_bypass = bool(
        cache_bypass_directives.intersection({"no-store", "no-cache"})
        or request.headers.get("x-cache-bypass", "").strip().lower()
        in {"1", "true", "yes"}
    )
    cache_fingerprint: str | None = None
    cache_write_allowed = cache_eligible and cache_service is not None and not cache_bypass

    if cache_eligible and cache_service is not None and cache_bypass:
        metrics.record_response_cache_event("bypass")
        response_headers["X-LLM-Gateway-Cache"] = "BYPASS"
    elif cache_eligible and cache_service is not None:
        cache_fingerprint = fingerprint_response_cache(
            effective_payload,
            team_id=team.id,
            routes=routes,
            routing_strategy=settings.routing_strategy,
        )
        cache_started = time.perf_counter()
        try:
            cached = await cache_service.get(
                team_id=team.id,
                fingerprint=cache_fingerprint,
            )
        except Exception:
            # Redis cache availability must never become inference availability.
            metrics.record_response_cache_event("error")
            response_headers["X-LLM-Gateway-Cache"] = "UNAVAILABLE"
        else:
            if cached is not None:
                cache_decision = await limiter.consume(
                    team_id=team.id,
                    api_key_id=team.api_key_id,
                    api_key_requests_per_minute=team.api_key_requests_per_minute,
                    api_key_tokens_per_minute=team.api_key_tokens_per_minute,
                    requests_per_minute=team.requests_per_minute,
                    tokens_per_minute=team.tokens_per_minute,
                    estimated_tokens=0,
                )
                if not cache_decision.allowed:
                    metrics.record_rate_limit_rejection()
                    raise rate_limit_exception(cache_decision)
                cache_latency_ms = int((time.perf_counter() - cache_started) * 1000)
                await billing.record_cache_hit(
                    session,
                    team_id=team.id,
                    provider=cached.provider,
                    model=cached.response.model,
                    prompt_tokens=cached.response.usage.prompt_tokens,
                    completion_tokens=cached.response.usage.completion_tokens,
                    latency_ms=cache_latency_ms,
                )
                metrics.record_response_cache_hit(
                    prompt_tokens=cached.response.usage.prompt_tokens,
                    completion_tokens=cached.response.usage.completion_tokens,
                )
                response_headers["X-LLM-Gateway-Cache"] = "HIT"
                return cached.response

            metrics.record_response_cache_event("miss")
            response_headers["X-LLM-Gateway-Cache"] = "MISS"
    elif not cache_eligible and not effective_payload.stream and idempotency_key_hash is None:
        metrics.record_response_cache_event("bypass")
        response_headers["X-LLM-Gateway-Cache"] = "BYPASS"
    elif cache_eligible and cache_service is None:
        response_headers["X-LLM-Gateway-Cache"] = "DISABLED"

    rate_token_reservation = estimate_reserved_tokens(
        effective_payload,
        settings.default_completion_max_tokens,
    )
    decision = await limiter.consume(
        team_id=team.id,
        api_key_id=team.api_key_id,
        api_key_requests_per_minute=team.api_key_requests_per_minute,
        api_key_tokens_per_minute=team.api_key_tokens_per_minute,
        requests_per_minute=team.requests_per_minute,
        tokens_per_minute=team.tokens_per_minute,
        estimated_tokens=rate_token_reservation,
    )
    if not decision.allowed:
        metrics.record_rate_limit_rejection()
        raise rate_limit_exception(decision)

    try:
        primary_route = routes[0]
        reservation = await billing.reserve(
            session,
            team_id=team.id,
            provider=primary_route.provider,
            model=primary_route.model,
            estimated_input_tokens=estimated_input_tokens,
            max_output_tokens=effective_payload.max_tokens or 0,
            routing_candidates=[(route.provider, route.model) for route in routes],
            idempotency_key_hash=idempotency_key_hash,
            request_fingerprint=request_fingerprint,
            requires_tool_calling=requires_tool_calling,
            requires_structured_outputs=requires_structured_outputs,
            requires_streaming=effective_payload.stream,
        )
    except BillingError as exc:
        if getattr(exc, "error_code", None) == "team_budget_exceeded":
            metrics.record_budget_rejection()
        await limiter.refund_tokens(
            team_id=team.id,
            api_key_id=team.api_key_id,
            api_key_tokens_per_minute=team.api_key_tokens_per_minute,
            tokens=rate_token_reservation,
            tokens_per_minute=team.tokens_per_minute,
        )
        raise
    except Exception:
        await limiter.refund_tokens(
            team_id=team.id,
            api_key_id=team.api_key_id,
            api_key_tokens_per_minute=team.api_key_tokens_per_minute,
            tokens=rate_token_reservation,
            tokens_per_minute=team.tokens_per_minute,
        )
        raise

    if isinstance(reservation, ChatCompletionResponse):
        await limiter.refund_tokens(
            team_id=team.id,
            api_key_id=team.api_key_id,
            api_key_tokens_per_minute=team.api_key_tokens_per_minute,
            tokens=rate_token_reservation,
            tokens_per_minute=team.tokens_per_minute,
        )
        response.headers["Idempotency-Replayed"] = "true"
        return reservation

    if effective_payload.stream:
        async def stream_body():
            started_at = time.perf_counter()
            response_id = f"chatcmpl-{uuid4().hex}"
            created = int(time.time())
            response_model: str | None = None
            actual_provider: str | None = None
            usage = None
            emitted_anything = False
            settled = False

            def encode_chunk(
                *,
                delta: dict | None = None,
                finish_reason: str | None = None,
                chunk_usage: dict | None = None,
                choices: list | None = None,
            ) -> str:
                body = {
                    "id": response_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": response_model or routes[0].model,
                    "choices": choices if choices is not None else [
                        {
                            "index": 0,
                            "delta": delta or {},
                            "finish_reason": finish_reason,
                        }
                    ],
                }
                if chunk_usage is not None:
                    body["usage"] = chunk_usage
                return f"data: {json.dumps(body, separators=(',', ':'), ensure_ascii=False)}\n\n"

            async def settle_stream_failure(error_code: str) -> None:
                nonlocal settled
                if settled:
                    return
                try:
                    await billing.settle_failure(
                        session,
                        reservation=reservation,
                        error_code=error_code,
                        latency_ms=int((time.perf_counter() - started_at) * 1000),
                    )
                finally:
                    await limiter.refund_tokens(
                        team_id=team.id,
                        api_key_id=team.api_key_id,
                        api_key_tokens_per_minute=team.api_key_tokens_per_minute,
                        tokens=rate_token_reservation,
                        tokens_per_minute=team.tokens_per_minute,
                    )
                settled = True

            try:
                async for event in service.stream_with_route(effective_payload, routes=routes):
                    actual_provider = event.provider or actual_provider

                    if not emitted_anything:
                        response_model = event.model or response_model
                        response_id = event.response_id or response_id
                        created = event.created or created
                        emitted_anything = True
                        yield encode_chunk(delta={"role": "assistant"})

                    if event.content:
                        yield encode_chunk(delta={"content": event.content})
                    if event.tool_calls:
                        yield encode_chunk(
                            delta={
                                "tool_calls": [
                                    call.model_dump(exclude_none=True)
                                    for call in event.tool_calls
                                ]
                            }
                        )
                    if event.finish_reason is not None:
                        yield encode_chunk(finish_reason=event.finish_reason)
                    if event.usage is not None:
                        usage = event.usage

                if not emitted_anything or usage is None or actual_provider is None:
                    raise RuntimeError("The provider stream ended without complete usage metadata.")

                latency_ms = int((time.perf_counter() - started_at) * 1000)
                actual_cost = await billing.settle_success(
                    session,
                    reservation=reservation,
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    latency_ms=latency_ms,
                    provider=actual_provider,
                    model=response_model or routes[0].model,
                )
                settled = True
                metrics.record_completion(
                    provider=actual_provider,
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    actual_cost_usd=float(actual_cost),
                )
                unused_rate_reservation = max(
                    0,
                    rate_token_reservation - usage.total_tokens,
                )
                if unused_rate_reservation:
                    await limiter.refund_tokens(
                        team_id=team.id,
                        api_key_id=team.api_key_id,
                        api_key_tokens_per_minute=team.api_key_tokens_per_minute,
                        tokens=unused_rate_reservation,
                        tokens_per_minute=team.tokens_per_minute,
                    )

                yield encode_chunk(
                    chunk_usage={
                        "prompt_tokens": usage.prompt_tokens,
                        "completion_tokens": usage.completion_tokens,
                        "total_tokens": usage.total_tokens,
                    },
                    choices=[],
                )
                yield "data: [DONE]\n\n"
            except asyncio.CancelledError:
                await settle_stream_failure("client_disconnected")
                raise
            except Exception as exc:
                error_code = getattr(exc, "error_code", "stream_interrupted")
                try:
                    await settle_stream_failure(error_code)
                except Exception:
                    # Preserve the stream protocol even when reconciliation itself fails.
                    error_code = "billing_reconciliation_failed"
                yield (
                    "data: "
                    + json.dumps(
                        {
                            "error": {
                                "message": "The completion stream could not be completed.",
                                "type": "stream_error",
                                "code": error_code,
                            }
                        },
                        separators=(",", ":"),
                    )
                    + "\n\n"
                )
                yield "data: [DONE]\n\n"

        return StreamingResponse(
            stream_body(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    started_at = time.perf_counter()
    try:
        outcome = await service.complete_with_route(effective_payload, routes=routes)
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
                api_key_id=team.api_key_id,
                api_key_tokens_per_minute=team.api_key_tokens_per_minute,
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
        response_payload=(
            response.model_dump(mode="json")
            if idempotency_key_hash is not None
            else None
        ),
    )
    metrics.record_completion(
        provider=outcome.provider,
        prompt_tokens=response.usage.prompt_tokens,
        completion_tokens=response.usage.completion_tokens,
        actual_cost_usd=float(actual_cost),
    )

    if (
        cache_write_allowed
        and cache_fingerprint is not None
        and not response_has_tool_calls(response)
    ):
        try:
            stored = await cache_service.set(
                team_id=team.id,
                fingerprint=cache_fingerprint,
                provider=outcome.provider,
                response=response,
            )
            if not stored:
                metrics.record_response_cache_event("bypass")
        except Exception:
            # A failed cache write does not invalidate a successful provider response.
            metrics.record_response_cache_event("error")
            response_headers["X-LLM-Gateway-Cache"] = "UNAVAILABLE"

    actual_rate_tokens = response.usage.total_tokens
    unused_rate_reservation = max(0, rate_token_reservation - actual_rate_tokens)
    if unused_rate_reservation:
        await limiter.refund_tokens(
            team_id=team.id,
            api_key_id=team.api_key_id,
            api_key_tokens_per_minute=team.api_key_tokens_per_minute,
            tokens=unused_rate_reservation,
            tokens_per_minute=team.tokens_per_minute,
        )
    return response
