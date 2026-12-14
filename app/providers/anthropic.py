"""Anthropic Claude implementation of the provider contract."""

import json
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
    MessageToolCall,
    MessageToolCallFunction,
    NamedToolChoice,
    TokenUsage,
    ToolCallDelta,
    ToolCallDeltaFunction,
)

logger = logging.getLogger(__name__)


def _parse_tool_arguments(arguments: str) -> dict[str, Any]:
    try:
        parsed = json.loads(arguments)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ProviderRequestError() from exc
    if not isinstance(parsed, dict):
        raise ProviderRequestError()
    return parsed


def _anthropic_messages(request: ChatCompletionRequest) -> tuple[str | None, list[dict[str, Any]]]:
    """Translate OpenAI-style history and tool results into Anthropic content blocks."""
    system_parts: list[str] = []
    messages: list[dict[str, Any]] = []

    def append_message(role: str, content: Any) -> None:
        if messages and messages[-1]["role"] == role:
            existing = messages[-1]["content"]
            if not isinstance(existing, list):
                existing = [{"type": "text", "text": existing}]
                messages[-1]["content"] = existing
            if isinstance(content, list):
                existing.extend(content)
            else:
                existing.append({"type": "text", "text": content})
        else:
            messages.append({"role": role, "content": content})

    for item in request.messages:
        if item.role == "system":
            system_parts.append(item.content or "")
        elif item.role == "tool":
            append_message(
                "user",
                [{
                    "type": "tool_result",
                    "tool_use_id": item.tool_call_id,
                    "content": item.content or "",
                }],
            )
        elif item.role == "assistant" and item.tool_calls:
            blocks: list[dict[str, Any]] = []
            if item.content:
                blocks.append({"type": "text", "text": item.content})
            for call in item.tool_calls:
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": call.id,
                        "name": call.function.name,
                        "input": _parse_tool_arguments(call.function.arguments),
                    }
                )
            append_message("assistant", blocks)
        else:
            append_message(item.role, item.content or "")

    system = "\n\n".join(part for part in system_parts if part) or None
    return system, messages


def _anthropic_tool_options(request: ChatCompletionRequest) -> dict[str, Any]:
    if not request.tools:
        return {}
    tools = []
    for item in request.tools:
        function = item.function
        tool: dict[str, Any] = {
            "name": function.name,
            "input_schema": function.parameters,
        }
        if function.description:
            tool["description"] = function.description
        if function.strict:
            tool["strict"] = True
        tools.append(tool)

    options: dict[str, Any] = {"tools": tools}
    choice = request.tool_choice
    if choice == "none":
        options["tool_choice"] = {"type": "none"}
    elif choice == "required":
        options["tool_choice"] = {"type": "any"}
    elif isinstance(choice, NamedToolChoice):
        options["tool_choice"] = {
            "type": "tool",
            "name": choice.function.name,
        }
    elif choice == "auto":
        options["tool_choice"] = {"type": "auto"}
    return options


def _normalize_stop_reason(
    reason: str | None,
    tool_calls: list[MessageToolCall] | None,
) -> str | None:
    if tool_calls or reason == "tool_use":
        return "tool_calls"
    return {
        "end_turn": "stop",
        "stop_sequence": "stop",
        "max_tokens": "length",
    }.get(reason, reason)


def _normalize_tool_calls(blocks: list[Any]) -> list[MessageToolCall] | None:
    calls: list[MessageToolCall] = []
    for block in blocks:
        if getattr(block, "type", None) != "tool_use":
            continue
        call_id = getattr(block, "id", None)
        name = getattr(block, "name", None)
        arguments = getattr(block, "input", None)
        if not call_id or not name or not isinstance(arguments, dict):
            continue
        calls.append(
            MessageToolCall(
                id=call_id,
                type="function",
                function=MessageToolCallFunction(
                    name=name,
                    arguments=json.dumps(arguments, separators=(",", ":"), ensure_ascii=False),
                ),
            )
        )
    return calls or None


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

    def _payload(self, request: ChatCompletionRequest) -> tuple[dict[str, Any], dict[str, Any]]:
        system, messages = _anthropic_messages(request)
        if not messages:
            raise ProviderRequestError()
        payload: dict[str, Any] = {
            "model": request.model or self.default_model,
            "max_tokens": request.max_tokens or self._default_max_tokens,
            "messages": messages,
        }
        if system:
            payload["system"] = system
        if request.temperature is not None:
            payload["temperature"] = request.temperature

        options = _anthropic_tool_options(request)
        if request.response_format is not None:
            output_schema = dict(request.response_format.json_schema.schema_definition)
            if request.response_format.json_schema.description:
                output_schema.setdefault(
                    "description",
                    request.response_format.json_schema.description,
                )
            options["extra_body"] = {
                "output_config": {
                    "format": {
                        "type": "json_schema",
                        "schema": output_schema,
                    }
                }
            }
        return payload, options

    async def complete(self, request: ChatCompletionRequest) -> ChatCompletionResponse:
        client = self._get_client()
        payload, options = self._payload(request)
        try:
            message = await client.messages.create(**payload, **options)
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
            for block in getattr(message, "content", [])
            if getattr(block, "type", None) == "text" and getattr(block, "text", None)
        ]
        tool_calls = _normalize_tool_calls(getattr(message, "content", []))
        usage = message.usage
        return ChatCompletionResponse(
            id=message.id,
            created=int(datetime.now(timezone.utc).timestamp()),
            model=message.model,
            choices=[
                CompletionChoice(
                    index=0,
                    message=CompletionChoiceMessage(
                        content="\n".join(text_blocks) or None,
                        tool_calls=tool_calls,
                    ),
                    finish_reason=_normalize_stop_reason(message.stop_reason, tool_calls),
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
        """Stream text deltas and emit normalized tool calls with final provider usage."""
        client = self._get_client()
        payload, options = self._payload(request)
        try:
            async with client.messages.stream(**payload, **options) as message_stream:
                async for text in message_stream.text_stream:
                    if text:
                        yield ProviderStreamChunk(content=text)
                message = await message_stream.get_final_message()
                tool_calls = _normalize_tool_calls(getattr(message, "content", []))
                deltas = [
                    ToolCallDelta(
                        index=index,
                        id=call.id,
                        type="function",
                        function=ToolCallDeltaFunction(
                            name=call.function.name,
                            arguments=call.function.arguments,
                        ),
                    )
                    for index, call in enumerate(tool_calls or [])
                ]
                usage = message.usage
                yield ProviderStreamChunk(
                    tool_calls=deltas or None,
                    finish_reason=_normalize_stop_reason(message.stop_reason, tool_calls),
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
