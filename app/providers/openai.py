"""OpenAI implementation of the provider contract."""

import logging
from typing import Any

from openai import (
    APIConnectionError,
    APIError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    BadRequestError,
    RateLimitError,
)

from app.config import Settings
from app.providers.errors import (
    ProviderConfigurationError,
    ProviderRateLimitError,
    ProviderRequestError,
    ProviderUnavailableError,
)
from app.schemas import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    CompletionChoice,
    CompletionChoiceMessage,
    TokenUsage,
)

logger = logging.getLogger(__name__)


class OpenAIProvider:
    """Translate gateway requests to and from the OpenAI Python SDK."""

    name = "openai"

    def __init__(self, settings: Settings) -> None:
        self._api_key = (
            settings.openai_api_key.get_secret_value() if settings.openai_api_key else None
        )
        self._base_url = settings.openai_base_url or None
        self._default_model = settings.openai_model
        self._timeout = settings.provider_timeout_seconds
        self._client: AsyncOpenAI | None = None

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key)

    def _get_client(self) -> AsyncOpenAI:
        if not self.is_configured:
            raise ProviderConfigurationError()

        if self._client is None:
            options: dict[str, Any] = {
                "api_key": self._api_key,
                "timeout": self._timeout,
                # Keep retry ownership in the gateway as resilience policies are added.
                "max_retries": 0,
            }
            if self._base_url:
                options["base_url"] = self._base_url
            try:
                self._client = AsyncOpenAI(**options)
            except Exception as exc:
                logger.error("Could not initialize OpenAI client (%s)", type(exc).__name__)
                raise ProviderConfigurationError() from exc

        return self._client

    async def complete(self, request: ChatCompletionRequest) -> ChatCompletionResponse:
        client = self._get_client()
        model = request.model or self._default_model
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": message.role, "content": message.content}
                for message in request.messages
            ],
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens

        try:
            completion = await client.chat.completions.create(**payload)
        except AuthenticationError as exc:
            logger.warning("OpenAI authentication failed")
            raise ProviderConfigurationError() from exc
        except RateLimitError as exc:
            logger.warning("OpenAI rate limit reached")
            raise ProviderRateLimitError() from exc
        except (APITimeoutError, APIConnectionError) as exc:
            logger.warning("OpenAI connection or timeout failure (%s)", type(exc).__name__)
            raise ProviderUnavailableError() from exc
        except BadRequestError as exc:
            logger.info("OpenAI rejected a request")
            raise ProviderRequestError() from exc
        except APIStatusError as exc:
            if exc.status_code in (401, 403):
                raise ProviderConfigurationError() from exc
            if exc.status_code == 429:
                raise ProviderRateLimitError() from exc
            if exc.status_code >= 500:
                raise ProviderUnavailableError() from exc
            raise ProviderRequestError() from exc
        except APIError as exc:
            logger.warning("OpenAI API error (%s)", type(exc).__name__)
            raise ProviderUnavailableError() from exc

        usage = completion.usage
        return ChatCompletionResponse(
            id=completion.id,
            created=completion.created,
            model=completion.model,
            choices=[
                CompletionChoice(
                    index=choice.index,
                    message=CompletionChoiceMessage(
                        role="assistant",
                        content=choice.message.content,
                    ),
                    finish_reason=choice.finish_reason,
                )
                for choice in completion.choices
            ],
            usage=TokenUsage(
                prompt_tokens=usage.prompt_tokens if usage else 0,
                completion_tokens=usage.completion_tokens if usage else 0,
                total_tokens=usage.total_tokens if usage else 0,
            ),
        )

    async def aclose(self) -> None:
        """Close the SDK's async HTTP client if it was initialized."""
        if self._client is not None:
            await self._client.close()
            self._client = None
