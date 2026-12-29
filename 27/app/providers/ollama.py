"""Ollama local runtime implementation using its native chat API."""

import json
import logging
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import httpx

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


def _ollama_messages(request: ChatCompletionRequest) -> list[dict[str, Any]]:
    """Map portable tool history to Ollama's function arguments/tool_name message shape."""
    tool_names: dict[str, str] = {}
    messages: list[dict[str, Any]] = []
    for item in request.messages:
        if item.role == "assistant" and item.tool_calls:
            calls = []
            for call in item.tool_calls:
                tool_names[call.id] = call.function.name
                calls.append(
                    {
                        "function": {
                            "name": call.function.name,
                            "arguments": _parse_tool_arguments(call.function.arguments),
                        }
                    }
                )
            messages.append(
                {
                    "role": "assistant",
                    "content": item.content or "",
                    "tool_calls": calls,
                }
            )
        elif item.role == "tool":
            tool_message: dict[str, Any] = {
                "role": "tool",
                "content": item.content or "",
            }
            tool_name = item.name or tool_names.get(item.tool_call_id or "")
            if tool_name:
                tool_message["tool_name"] = tool_name
            messages.append(tool_message)
        else:
            messages.append(
                {
                    key: value
                    for key, value in item.model_dump(exclude_none=True).items()
                    if key not in {"tool_call_id", "name"}
                }
            )
    return messages


def _normalized_tool_calls(calls: Any) -> list[MessageToolCall] | None:
    if not calls:
        return None
    normalized: list[MessageToolCall] = []
    for item in calls:
        function = (
            item.get("function")
            if isinstance(item, dict)
            else getattr(item, "function", None)
        )
        if isinstance(function, dict):
            name = function.get("name")
            arguments = function.get("arguments", {})
        else:
            name = getattr(function, "name", None)
            arguments = getattr(function, "arguments", {})
        if not name:
            continue
        if isinstance(arguments, str):
            arguments_text = arguments
        else:
            arguments_text = json.dumps(arguments, separators=(",", ":"), ensure_ascii=False)
        call_id = (
            item.get("id") if isinstance(item, dict) else getattr(item, "id", None)
        ) or "call_" + uuid4().hex
        normalized.append(
            MessageToolCall(
                id=call_id,
                type="function",
                function=MessageToolCallFunction(name=name, arguments=arguments_text),
            )
        )
    return normalized or None


def _tool_choice_is_unsupported(request: ChatCompletionRequest) -> bool:
    return request.tool_choice == "required" or isinstance(request.tool_choice, NamedToolChoice)


class OllamaProvider:
    """Call a local or self-hosted Ollama server and normalize its response."""

    name = "ollama"

    def __init__(self, settings: Settings) -> None:
        self._base_url = settings.ollama_base_url.rstrip("/")
        self.default_model = settings.ollama_model
        self._timeout = settings.provider_timeout_seconds
        self._client: httpx.AsyncClient | None = None

    @property
    def is_configured(self) -> bool:
        """A configured endpoint is sufficient; readiness does not probe the daemon."""
        return bool(self._base_url)

    def _get_client(self) -> httpx.AsyncClient:
        if not self.is_configured:
            raise ProviderConfigurationError()
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
            )
        return self._client

    def _payload(self, request: ChatCompletionRequest, *, stream: bool) -> dict[str, Any]:
        if _tool_choice_is_unsupported(request):
            raise ProviderRequestError()
        payload: dict[str, Any] = {
            "model": request.model or self.default_model,
            "messages": _ollama_messages(request),
            "stream": stream,
        }
        options: dict[str, Any] = {}
        if request.temperature is not None:
            options["temperature"] = request.temperature
        if request.max_tokens is not None:
            options["num_predict"] = request.max_tokens
        if options:
            payload["options"] = options
        if request.response_format is not None:
            payload["format"] = request.response_format.json_schema.schema_definition
        if request.tools and request.tool_choice != "none":
            payload["tools"] = [
                tool.model_dump(exclude_none=True) for tool in request.tools
            ]
        return payload

    async def complete(self, request: ChatCompletionRequest) -> ChatCompletionResponse:
        payload = self._payload(request, stream=False)
        try:
            response = await self._get_client().post("/api/chat", json=payload)
            response.raise_for_status()
            data = response.json()
        except httpx.TimeoutException as exc:
            logger.warning("Ollama request timed out")
            raise ProviderUnavailableError() from exc
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            logger.warning("Ollama returned HTTP %s", status_code)
            if status_code in (401, 403):
                raise ProviderConfigurationError() from exc
            if status_code == 429:
                raise ProviderRateLimitError() from exc
            if status_code >= 500:
                raise ProviderUnavailableError() from exc
            raise ProviderRequestError() from exc
        except (httpx.RequestError, ValueError) as exc:
            logger.warning("Ollama connection or response failure (%s)", type(exc).__name__)
            raise ProviderUnavailableError() from exc

        message = data.get("message") or {}
        created_at = data.get("created_at")
        try:
            created = int(
                datetime.fromisoformat(created_at.replace("Z", "+00:00")).timestamp()
            )
        except (AttributeError, TypeError, ValueError):
            created = int(datetime.now(timezone.utc).timestamp())

        tool_calls = _normalized_tool_calls(message.get("tool_calls"))
        prompt_tokens = int(data.get("prompt_eval_count") or 0)
        completion_tokens = int(data.get("eval_count") or 0)
        return ChatCompletionResponse(
            id="ollama-" + uuid4().hex,
            created=created,
            model=data.get("model") or payload["model"],
            choices=[
                CompletionChoice(
                    index=0,
                    message=CompletionChoiceMessage(
                        content=message.get("content") or None,
                        tool_calls=tool_calls,
                    ),
                    finish_reason=(
                        "tool_calls" if tool_calls else data.get("done_reason") or "stop"
                    ),
                )
            ],
            usage=TokenUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
            ),
        )

    async def stream(
        self,
        request: ChatCompletionRequest,
    ) -> AsyncIterator[ProviderStreamChunk]:
        """Stream Ollama text and function calls, then emit final usage."""
        payload = self._payload(request, stream=True)
        seen_tool_signatures: set[str] = set()
        has_tool_calls = False
        try:
            async with self._get_client().stream(
                "POST",
                "/api/chat",
                json=payload,
            ) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    data = json.loads(line)
                    message = data.get("message") or {}
                    content = message.get("content")
                    done = bool(data.get("done"))
                    tool_calls = None
                    raw_calls = message.get("tool_calls") or []
                    if raw_calls:
                        tool_calls = []
                        for index, raw_call in enumerate(raw_calls):
                            function = raw_call.get("function") or {}
                            signature = json.dumps(
                                function,
                                sort_keys=True,
                                separators=(",", ":"),
                                ensure_ascii=False,
                            )
                            if signature in seen_tool_signatures:
                                continue
                            seen_tool_signatures.add(signature)
                            has_tool_calls = True
                            normalized = _normalized_tool_calls([raw_call])
                            if normalized:
                                call = normalized[0]
                                tool_calls.append(
                                    ToolCallDelta(
                                        index=index,
                                        id=call.id,
                                        type="function",
                                        function=ToolCallDeltaFunction(
                                            name=call.function.name,
                                            arguments=call.function.arguments,
                                        ),
                                    )
                                )
                    usage = None
                    if done:
                        prompt_tokens = int(data.get("prompt_eval_count") or 0)
                        completion_tokens = int(data.get("eval_count") or 0)
                        usage = TokenUsage(
                            prompt_tokens=prompt_tokens,
                            completion_tokens=completion_tokens,
                            total_tokens=prompt_tokens + completion_tokens,
                        )
                    if content or done or tool_calls:
                        yield ProviderStreamChunk(
                            content=content or None,
                            tool_calls=tool_calls or None,
                            finish_reason=(
                                "tool_calls"
                                if has_tool_calls
                                else data.get("done_reason") or "stop"
                            ) if done else None,
                            usage=usage,
                            response_id=None,
                            created=None,
                            model=data.get("model") or payload["model"],
                        )
        except httpx.TimeoutException as exc:
            logger.warning("Ollama streaming request timed out")
            raise ProviderUnavailableError() from exc
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            logger.warning("Ollama streaming endpoint returned HTTP %s", status_code)
            if status_code in (401, 403):
                raise ProviderConfigurationError() from exc
            if status_code == 429:
                raise ProviderRateLimitError() from exc
            if status_code >= 500:
                raise ProviderUnavailableError() from exc
            raise ProviderRequestError() from exc
        except (httpx.RequestError, ValueError) as exc:
            logger.warning(
                "Ollama streaming connection or response failure (%s)",
                type(exc).__name__,
            )
            raise ProviderUnavailableError() from exc

    async def aclose(self) -> None:
        """Close the underlying HTTP connection pool."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None
