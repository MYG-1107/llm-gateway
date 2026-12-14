"""OpenAI implementation of the provider contract."""

import logging
from collections.abc import AsyncIterator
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
    MessageToolCall,
    MessageToolCallFunction,
    TokenUsage,
    ToolCallDelta,
    ToolCallDeltaFunction,
)

logger = logging.getLogger(__name__)


def _message_payload(request: ChatCompletionRequest) -> list[dict[str, Any]]:
    return [message.model_dump(exclude_none=True) for message in request.messages]


def _tool_choice_payload(request: ChatCompletionRequest) -> Any:
    choice = request.tool_choice
    if choice is None or isinstance(choice, str):
        return choice
    return choice.model_dump(exclude_none=True)


def _normalized_tool_calls(calls: Any) -> list[MessageToolCall] | None:
    if not calls:
        return None
    normalized: list[MessageToolCall] = []
    for call in calls:
        function = getattr(call, "function", None)
        name = getattr(function, "name", None)
        arguments = getattr(function, "arguments", None)
        call_id = getattr(call, "id", None)
        if not call_id or not name or arguments is None:
            continue
        normalized.append(
            MessageToolCall(
                id=call_id,
                type="function",
                function=MessageToolCallFunction(name=name, arguments=arguments),
            )
        )
    return normalized or None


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

    def _payload(self, request: ChatCompletionRequest) -> dict[str, Any]:
        model = request.model or self._default_model
        payload: dict[str, Any] = {"model": model, "messages": _message_payload(request)}
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        if request.response_format is not None:
            payload["response_format"] = request.response_format.model_dump(
                by_alias=True,
                exclude_none=True,
            )
        if request.tools is not None:
            payload["tools"] = [
                tool.model_dump(exclude_none=True) for tool in request.tools
            ]
        if request.tool_choice is not None:
            payload["tool_choice"] = _tool_choice_payload(request)
        return payload

    async def complete(self, request: ChatCompletionRequest) -> ChatCompletionResponse:
        client = self._get_client()
        payload = self._payload(request)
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
                        tool_calls=_normalized_tool_calls(
                            getattr(choice.message, "tool_calls", None)
                        ),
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

    async def stream(
        self,
        request: ChatCompletionRequest,
    ) -> AsyncIterator[ProviderStreamChunk]:
        """Stream text and incremental function-call fragments from OpenAI."""
        client = self._get_client()
        payload = self._payload(request)
        stream = None
        try:
            stream = await client.chat.completions.create(
                **payload,
                stream=True,
                stream_options={"include_usage": True},
            )
            async for chunk in stream:
                usage = None
                if chunk.usage is not None:
                    usage = TokenUsage(
                        prompt_tokens=chunk.usage.prompt_tokens or 0,
                        completion_tokens=chunk.usage.completion_tokens or 0,
                        total_tokens=chunk.usage.total_tokens or 0,
                    )
                choice = chunk.choices[0] if chunk.choices else None
                delta = getattr(choice, "delta", None) if choice is not None else None
                content = getattr(delta, "content", None) if delta is not None else None
                finish_reason = (
                    getattr(choice, "finish_reason", None) if choice is not None else None
                )
                raw_calls = getattr(delta, "tool_calls", None) if delta is not None else None
                tool_calls = None
                if raw_calls:
                    tool_calls = []
                    for call in raw_calls:
                        function = getattr(call, "function", None)
                        tool_calls.append(
                            ToolCallDelta(
                                index=getattr(call, "index", 0),
                                id=getattr(call, "id", None),
                                type=getattr(call, "type", None),
                                function=(
                                    ToolCallDeltaFunction(
                                        name=getattr(function, "name", None),
                                        arguments=getattr(function, "arguments", None),
                                    )
                                    if function is not None
                                    else None
                                ),
                            )
                        )
                if (
                    content is not None
                    or tool_calls
                    or finish_reason is not None
                    or usage is not None
                ):
                    yield ProviderStreamChunk(
                        content=content,
                        tool_calls=tool_calls,
                        finish_reason=finish_reason,
                        usage=usage,
                        response_id=getattr(chunk, "id", None),
                        created=getattr(chunk, "created", None),
                        model=getattr(chunk, "model", None) or payload["model"],
                    )
        except AuthenticationError as exc:
            logger.warning("OpenAI authentication failed")
            raise ProviderConfigurationError() from exc
        except RateLimitError as exc:
            logger.warning("OpenAI rate limit reached")
            raise ProviderRateLimitError() from exc
        except (APITimeoutError, APIConnectionError) as exc:
            logger.warning(
                "OpenAI streaming connection or timeout failure (%s)",
                type(exc).__name__,
            )
            raise ProviderUnavailableError() from exc
        except BadRequestError as exc:
            logger.info("OpenAI rejected a streaming request")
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
            logger.warning("OpenAI streaming API error (%s)", type(exc).__name__)
            raise ProviderUnavailableError() from exc
        finally:
            if stream is not None:
                await stream.close()

    async def aclose(self) -> None:
        """Close the SDK's async HTTP client if it was initialized."""
        if self._client is not None:
            await self._client.close()
            self._client = None
