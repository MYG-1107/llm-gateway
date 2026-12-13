"""FastAPI application entry point and factory."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.v1.health import router as health_router
from app.api.v1.router import router as v1_router
from app.config import Settings
from app.providers.base import ChatCompletionProvider
from app.providers.errors import ProviderError
from app.providers.openai import OpenAIProvider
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
) -> FastAPI:
    """Create an application instance; provider injection keeps tests isolated."""
    app_settings = settings or Settings()
    actual_provider = provider or OpenAIProvider(app_settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        configure_logging(app_settings.log_level)
        yield
        await actual_provider.aclose()

    application = FastAPI(
        title=app_settings.app_name,
        version="0.1.0",
        description="A provider-neutral API foundation for LLM applications.",
        lifespan=lifespan,
    )
    application.state.settings = app_settings
    application.state.chat_service = ChatCompletionService(
        provider=actual_provider,
        default_model=app_settings.openai_model,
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

    application.include_router(health_router)
    application.include_router(v1_router)
    return application


app = create_app()
