"""Anthropic Claude implementation of the provider contract."""

import logging
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Any

from anthropic import (
    APIConnectionError,
    APIError,
    APIStatusError,
    APITimeoutError,
    AsyncAnthropic,
    AuthenticationError,
    BadRequestError,
    RateLimitError,
)

from app.config import Settings
from app.providers.base import ProviderStreamChunk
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


class AnthropicProvider:
    """Translate gateway chat requests to Anthropic's Messages API."""

    name = "anthropic"

    def __init__(self, settings: Settings) -> None:
        self._api_key = (
            settings.anthropic_api_key.get_secret_value()
            if settings.anthropic_api_key
            else None
        )
        self.default_model = settings.anthropic_model
        self._default_max_tokens = settings.anthropic_max_tokens
        self._timeout = settings.provider_timeout_seconds
        self._client: AsyncAnthropic | None = None

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key)

    def _get_client(self) -> AsyncAnthropic:
        if not self.is_configured:
            raise ProviderConfigurationError()

        if self._client is None:
            try:
                self._client = AsyncAnthropic(
                    api_key=self._api_key,
                    timeout=self._timeout,
                    max_retries=0,
                )
            except Exception as exc:
                logger.error("Could not initialize Anthropic client (%s)", type(exc).__name__)
                raise ProviderConfigurationError() from exc

        return self._client

    async def complete(self, request: ChatCompletionRequest) -> ChatCompletionResponse:
        client = self._get_client()
        system_parts = [item.content for item in request.messages if item.role == "system"]
        messages = [
            {"role": item.role, "content": item.content}
            for item in request.messages
            if item.role != "system"
        ]
        if not messages:
            raise ProviderRequestError()

        payload: dict[str, Any] = {
            "model": request.model or self.default_model,
            "max_tokens": request.max_tokens or self._default_max_tokens,
            "messages": messages,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if request.temperature is not None:
            payload["temperature"] = request.temperature

        anthropic_options: dict[str, Any] = {}
        if request.response_format is not None:
            output_schema = dict(request.response_format.json_schema.schema_definition)
            if request.response_format.json_schema.description:
                output_schema.setdefault(
                    "description",
                    request.response_format.json_schema.description,
                )
            anthropic_options["extra_body"] = {
                "output_config": {
                    "format": {
                        "type": "json_schema",
                        "schema": output_schema,
                    }
                }
            }

        try:
            message = await client.messages.create(**payload, **anthropic_options)
        except AuthenticationError as exc:
            logger.warning("Anthropic authentication failed")
            raise ProviderConfigurationError() from exc
        except RateLimitError as exc:
            logger.warning("Anthropic rate limit reached")
            raise ProviderRateLimitError() from exc
        except (APITimeoutError, APIConnectionError) as exc:
            logger.warning("Anthropic connection or timeout failure (%s)", type(exc).__name__)
            raise ProviderUnavailableError() from exc
        except BadRequestError as exc:
            logger.info("Anthropic rejected a request")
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
            logger.warning("Anthropic API error (%s)", type(exc).__name__)
            raise ProviderUnavailableError() from exc

        text_blocks = [
            block.text
            for block in message.content
            if getattr(block, "type", None) == "text" and getattr(block, "text", None)
        ]
        content = "\n".join(text_blocks) or None
        usage = message.usage
        return ChatCompletionResponse(
            id=message.id,
            created=int(datetime.now(timezone.utc).timestamp()),
            model=message.model,
            choices=[
                CompletionChoice(
                    index=0,
                    message=CompletionChoiceMessage(content=content),
                    finish_reason=message.stop_reason,
                )
            ],
            usage=TokenUsage(
                prompt_tokens=usage.input_tokens,
                completion_tokens=usage.output_tokens,
                total_tokens=usage.input_tokens + usage.output_tokens,
            ),
        )

    async def stream(
        self,
        request: ChatCompletionRequest,
    ) -> AsyncIterator[ProviderStreamChunk]:
        """Stream Anthropic text deltas and emit exact usage from the final message."""
        client = self._get_client()
        system_parts = [item.content for item in request.messages if item.role == "system"]
        messages = [
            {"role": item.role, "content": item.content}
            for item in request.messages
            if item.role != "system"
        ]
        if not messages:
            raise ProviderRequestError()

        payload: dict[str, Any] = {
            "model": request.model or self.default_model,
            "max_tokens": request.max_tokens or self._default_max_tokens,
            "messages": messages,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if request.temperature is not None:
            payload["temperature"] = request.temperature

        anthropic_options: dict[str, Any] = {}
        if request.response_format is not None:
            output_schema = dict(request.response_format.json_schema.schema_definition)
            if request.response_format.json_schema.description:
                output_schema.setdefault(
                    "description",
                    request.response_format.json_schema.description,
                )
            anthropic_options["extra_body"] = {
                "output_config": {
                    "format": {
                        "type": "json_schema",
                        "schema": output_schema,
                    }
                }
            }

        try:
            async with client.messages.stream(**payload, **anthropic_options) as message_stream:
                async for text in message_stream.text_stream:
                    if text:
                        yield ProviderStreamChunk(content=text)
                message = await message_stream.get_final_message()
                usage = message.usage
                yield ProviderStreamChunk(
                    finish_reason=message.stop_reason,
                    usage=TokenUsage(
                        prompt_tokens=usage.input_tokens or 0,
                        completion_tokens=usage.output_tokens or 0,
                        total_tokens=(usage.input_tokens or 0) + (usage.output_tokens or 0),
                    ),
                    response_id=message.id,
                    created=int(datetime.now(timezone.utc).timestamp()),
                    model=message.model or payload["model"],
                )
        except AuthenticationError as exc:
            logger.warning("Anthropic authentication failed")
            raise ProviderConfigurationError() from exc
        except RateLimitError as exc:
            logger.warning("Anthropic rate limit reached")
            raise ProviderRateLimitError() from exc
        except (APITimeoutError, APIConnectionError) as exc:
            logger.warning(
                "Anthropic streaming connection or timeout failure (%s)",
                type(exc).__name__,
            )
            raise ProviderUnavailableError() from exc
        except BadRequestError as exc:
            logger.info("Anthropic rejected a streaming request")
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
            logger.warning("Anthropic streaming API error (%s)", type(exc).__name__)
            raise ProviderUnavailableError() from exc

    async def aclose(self) -> None:
        """Close the SDK's async HTTP client if it was initialized."""
        if self._client is not None:
            await self._client.close()
            self._client = None
