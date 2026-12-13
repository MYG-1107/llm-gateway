"""FastAPI application entry point and factory."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1.admin import router as admin_router
from app.api.v1.billing_admin import router as billing_admin_router
from app.api.v1.health import router as health_router
from app.api.v1.router import router as v1_router
from app.billing.errors import BillingError
from app.billing.service import UsageBillingService
from app.config import Settings
from app.database import create_database
from app.providers.anthropic import AnthropicProvider
from app.providers.base import ChatCompletionProvider
from app.providers.errors import ProviderError
from app.providers.ollama import OllamaProvider
from app.providers.openai import OpenAIProvider
from app.rate_limiting.base import RateLimiter
from app.rate_limiting.redis_limiter import RedisTokenBucketLimiter
from app.resilience.circuit_breaker import CircuitBreakerRegistry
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
    service = ChatCompletionService(
        provider=None,
        default_model=default_models.get(default_provider, app_settings.openai_model),
        providers=provider_registry,
        default_provider=default_provider,
        default_models=default_models,
        fallback_providers=app_settings.fallback_providers,
        max_retries=app_settings.provider_retry_attempts,
        retry_base_seconds=app_settings.provider_retry_base_seconds,
        retry_max_seconds=app_settings.provider_retry_max_seconds,
        circuit_breaker=circuit_breaker,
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
            yield
        finally:
            await service.aclose()
            await actual_rate_limiter.aclose()
            if database_engine is not None:
                await database_engine.dispose()

    application = FastAPI(
        title=app_settings.app_name,
        version="0.5.0",
        description=(
            "A multi-provider LLM gateway with team quotas, budgets, provider routing, "
            "and resilience controls."
        ),
        lifespan=lifespan,
    )
    application.state.settings = app_settings
    application.state.chat_service = service
    application.state.session_factory = actual_session_factory
    application.state.rate_limiter = actual_rate_limiter
    application.state.circuit_breaker = circuit_breaker
    application.state.billing_service = UsageBillingService(
        reservation_ttl_seconds=app_settings.budget_reservation_ttl_seconds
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
    return application


app = create_app()
