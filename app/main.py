"""FastAPI application entry point and factory."""

import hmac
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse, Response
from opentelemetry.context import attach, detach
from opentelemetry.propagate import extract
from opentelemetry.trace import Status, StatusCode
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.middleware.trustedhost import TrustedHostMiddleware
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1.admin import router as admin_router
from app.api.v1.billing_admin import router as billing_admin_router
from app.api.v1.health import router as health_router
from app.api.v1.router import router as v1_router
from app.billing.errors import BillingError
from app.billing.service import UsageBillingService
from app.cache.redis_response_cache import RedisResponseCache
from app.cache.response import ResponseCache
from app.config import Settings
from app.database import create_database
from app.providers.anthropic import AnthropicProvider
from app.providers.base import ChatCompletionProvider
from app.providers.errors import ProviderError
from app.providers.ollama import OllamaProvider
from app.providers.openai import OpenAIProvider
from app.observability.metrics import GatewayMetrics
from app.observability.tracing import create_tracer_provider
from app.rate_limiting.base import RateLimiter
from app.rate_limiting.redis_limiter import RedisTokenBucketLimiter
from app.resilience.circuit_breaker import CircuitBreakerRegistry
from app.resilience.routing_telemetry import RoutingTelemetry
from app.security.middleware import RequestBodyLimitMiddleware
from app.services.chat import ChatCompletionService


def configure_logging(level: str) -> None:
    """Configure concise application logging without logging request content."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        level=numeric_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


def create_app(
    settings: Settings | None = None,
    provider: ChatCompletionProvider | None = None,
    providers: dict[str, ChatCompletionProvider] | None = None,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    rate_limiter: RateLimiter | None = None,
    response_cache: ResponseCache | None = None,
) -> FastAPI:
    """Create an app with injectable providers, database sessions, and limiter."""
    if provider is not None and providers is not None:
        raise ValueError("Pass either provider or providers, not both.")

    app_settings = settings or Settings()
    if providers is not None:
        provider_registry = providers
        default_provider = app_settings.default_provider
    elif provider is not None:
        provider_registry = {provider.name: provider}
        default_provider = provider.name
    else:
        provider_registry = {
            "openai": OpenAIProvider(app_settings),
            "anthropic": AnthropicProvider(app_settings),
            "ollama": OllamaProvider(app_settings),
        }
        default_provider = app_settings.default_provider

    redis_client = None
    if rate_limiter is None:
        redis_client = Redis.from_url(
            app_settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
        )
        actual_rate_limiter: RateLimiter = RedisTokenBucketLimiter(
            redis_client,
            key_prefix=app_settings.redis_key_prefix,
        )
    else:
        actual_rate_limiter = rate_limiter

    actual_response_cache = response_cache
    if (
        actual_response_cache is None
        and redis_client is not None
        and app_settings.response_cache_enabled
    ):
        actual_response_cache = RedisResponseCache(
            redis_client,
            key_prefix=app_settings.redis_key_prefix,
            ttl_seconds=app_settings.response_cache_ttl_seconds,
            max_entry_bytes=app_settings.response_cache_max_bytes,
        )

    default_models = {
        "openai": app_settings.openai_model,
        "anthropic": app_settings.anthropic_model,
        "ollama": app_settings.ollama_model,
    }
    for registered_name in provider_registry:
        default_models.setdefault(registered_name, app_settings.openai_model)

    circuit_breaker = CircuitBreakerRegistry(
        redis_client,
        key_prefix=app_settings.redis_key_prefix,
        failure_threshold=app_settings.circuit_breaker_failure_threshold,
        recovery_timeout_seconds=app_settings.circuit_breaker_recovery_seconds,
    )
    routing_telemetry = RoutingTelemetry(
        redis_client,
        key_prefix=app_settings.redis_key_prefix,
        latency_ewma_alpha=app_settings.routing_latency_ewma_alpha,
        failure_ewma_alpha=app_settings.routing_failure_ewma_alpha,
        observation_ttl_seconds=app_settings.routing_observation_ttl_seconds,
    )
    gateway_metrics = GatewayMetrics()
    for provider_name in provider_registry:
        gateway_metrics.set_circuit_state(provider_name, "unknown")
    tracer_provider = create_tracer_provider(app_settings)

    service = ChatCompletionService(
        provider=None,
        default_model=default_models.get(default_provider, app_settings.openai_model),
        providers=provider_registry,
        default_provider=default_provider,
        default_models=default_models,
        fallback_providers=app_settings.fallback_providers,
        routing_strategy=app_settings.routing_strategy,
        latency_ewma_alpha=app_settings.routing_latency_ewma_alpha,
        routing_telemetry=routing_telemetry,
        max_retries=app_settings.provider_retry_attempts,
        retry_base_seconds=app_settings.provider_retry_base_seconds,
        retry_max_seconds=app_settings.provider_retry_max_seconds,
        circuit_breaker=circuit_breaker,
        metrics=gateway_metrics,
        tracer=tracer_provider.get_tracer("llm_gateway.providers"),
    )

    database_engine = None
    if session_factory is None:
        database_engine, actual_session_factory = create_database(app_settings.database_url)
    else:
        actual_session_factory = session_factory

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        configure_logging(app_settings.log_level)
        try:
            # Read the shared Redis circuit state so metrics reflect persisted state
            # immediately after a worker starts.
            await service.provider_health()
            yield
        finally:
            await service.aclose()
            await actual_rate_limiter.aclose()
            if database_engine is not None:
                await database_engine.dispose()
            tracer_provider.force_flush(timeout_millis=5000)
            tracer_provider.shutdown()

    is_production = app_settings.app_env.strip().lower() == "production"
    application = FastAPI(
        title=app_settings.app_name,
        version="0.18.0",
        description=(
            "A multi-provider LLM gateway with model limits, team usage governance, "
            "and response caching, "
            "idempotent requests, tool "
            "calling, structured outputs, budgets, routing, resilience, and observability."
        ),
        docs_url=None if is_production else "/docs",
        redoc_url=None if is_production else "/redoc",
        openapi_url=None if is_production else "/openapi.json",
        lifespan=lifespan,
    )
    application.state.settings = app_settings
    application.state.chat_service = service
    application.state.session_factory = actual_session_factory
    application.state.rate_limiter = actual_rate_limiter
    application.state.response_cache = actual_response_cache
    application.state.circuit_breaker = circuit_breaker
    application.state.routing_telemetry = routing_telemetry
    application.state.gateway_metrics = gateway_metrics
    application.state.tracer_provider = tracer_provider
    application.state.billing_service = UsageBillingService(
        reservation_ttl_seconds=app_settings.budget_reservation_ttl_seconds,
        idempotency_ttl_seconds=app_settings.idempotency_ttl_seconds,
    )

    @application.exception_handler(ProviderError)
    async def handle_provider_error(
        _request: Request,
        exc: ProviderError,
    ) -> JSONResponse:
        logging.getLogger(__name__).warning("Provider operation failed: %s", exc.error_code)
        return JSONResponse(
            status_code=exc.http_status_code,
            content={
                "error": {
                    "message": exc.public_message,
                    "type": exc.error_type,
                    "code": exc.error_code,
                }
            },
        )

    @application.exception_handler(BillingError)
    async def handle_billing_error(
        _request: Request,
        exc: BillingError,
    ) -> JSONResponse:
        logging.getLogger(__name__).warning("Billing operation failed: %s", exc.error_code)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "message": exc.public_message,
                    "type": "billing_error",
                    "code": exc.error_code,
                }
            },
        )

    application.include_router(health_router)
    application.include_router(v1_router)
    application.include_router(admin_router)
    application.include_router(billing_admin_router)

    http_tracer = tracer_provider.get_tracer("llm_gateway.http")

    @application.middleware("http")
    async def collect_http_metrics(request: Request, call_next):
        """Trace matched routes while excluding raw paths, queries, and headers."""
        started_at = time.perf_counter()
        gateway_metrics.http_requests_in_progress.inc()
        status_code = 500
        route_template = "unmatched"

        # Only W3C trace context is extracted; arbitrary baggage and request headers
        # are not copied into spans.
        carrier = {}
        traceparent = request.headers.get("traceparent")
        tracestate = request.headers.get("tracestate")
        if traceparent:
            carrier["traceparent"] = traceparent
        if tracestate:
            carrier["tracestate"] = tracestate
        parent_context = extract(carrier)
        context_token = attach(parent_context)
        try:
            with http_tracer.start_as_current_span(
                "http.server.request",
                record_exception=False,
                set_status_on_exception=False,
            ) as span:
                span.set_attribute("http.request.method", request.method.upper())
                try:
                    response = await call_next(request)
                    status_code = response.status_code
                    route_object = request.scope.get("route")
                    route_template = getattr(route_object, "path", "unmatched")
                    span.update_name(f"{request.method.upper()} {route_template}")
                    span.set_attribute("http.route", route_template)
                    span.set_attribute("http.response.status_code", status_code)
                    if status_code >= 500:
                        span.set_status(Status(StatusCode.ERROR, "server_error"))
                    response.headers["X-Content-Type-Options"] = "nosniff"
                    response.headers["X-Frame-Options"] = "DENY"
                    response.headers["Referrer-Policy"] = "no-referrer"
                    response.headers["Permissions-Policy"] = (
                        "camera=(), microphone=(), geolocation=()"
                    )
                    if app_settings.hsts_enabled:
                        response.headers["Strict-Transport-Security"] = (
                            "max-age=31536000; includeSubDomains"
                        )
                    return response
                except Exception:
                    span.set_status(Status(StatusCode.ERROR, "internal_server_error"))
                    span.set_attribute("http.response.status_code", 500)
                    raise
        finally:
            detach(context_token)
            gateway_metrics.http_requests_in_progress.dec()
            if route_template != "/metrics":
                gateway_metrics.observe_http_request(
                    method=request.method,
                    route=route_template,
                    status_code=status_code,
                    duration_seconds=time.perf_counter() - started_at,
                )

    application.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=app_settings.allowed_hosts,
    )
    application.add_middleware(
        RequestBodyLimitMiddleware,
        max_body_bytes=app_settings.max_request_body_bytes,
    )

    @application.get("/metrics", include_in_schema=False)
    async def prometheus_metrics(request: Request) -> Response:
        """Expose metrics only to a configured scrape/admin bearer token."""
        configured_metrics_token = (
            app_settings.metrics_bearer_token.get_secret_value().strip()
            if app_settings.metrics_bearer_token
            else ""
        )
        expected = configured_metrics_token or (
            app_settings.admin_api_token.get_secret_value()
            if app_settings.admin_api_token
            else ""
        )
        if not expected:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Metrics are disabled until METRICS_BEARER_TOKEN or ADMIN_API_TOKEN is set.",
            )
        authorization = request.headers.get("authorization", "")
        scheme, _, supplied = authorization.partition(" ")
        if scheme.lower() != "bearer" or not supplied or not hmac.compare_digest(
            supplied, expected
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="A valid metrics bearer token is required.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        payload = generate_latest(gateway_metrics.registry)
        return Response(
            content=payload,
            headers={"Content-Type": CONTENT_TYPE_LATEST},
        )

    return application


app = create_app()
