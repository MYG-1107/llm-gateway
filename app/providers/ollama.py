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
    TokenUsage,
)

logger = logging.getLogger(__name__)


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

    async def complete(self, request: ChatCompletionRequest) -> ChatCompletionResponse:
        payload: dict[str, Any] = {
            "model": request.model or self.default_model,
            "messages": [
                {"role": item.role, "content": item.content}
                for item in request.messages
            ],
            "stream": False,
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

        prompt_tokens = int(data.get("prompt_eval_count") or 0)
        completion_tokens = int(data.get("eval_count") or 0)
        return ChatCompletionResponse(
            id=f"ollama-{uuid4().hex}",
            created=created,
            model=data.get("model") or payload["model"],
            choices=[
                CompletionChoice(
                    index=0,
                    message=CompletionChoiceMessage(
                        content=message.get("content"),
                    ),
                    finish_reason=data.get("done_reason") or "stop",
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
        """Stream Ollama newline-delimited chat events and final token accounting."""
        model = request.model or self.default_model
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": item.role, "content": item.content}
                for item in request.messages
            ],
            "stream": True,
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
                    usage = None
                    if done:
                        prompt_tokens = int(data.get("prompt_eval_count") or 0)
                        completion_tokens = int(data.get("eval_count") or 0)
                        usage = TokenUsage(
                            prompt_tokens=prompt_tokens,
                            completion_tokens=completion_tokens,
                            total_tokens=prompt_tokens + completion_tokens,
                        )
                    if content or done:
                        yield ProviderStreamChunk(
                            content=content or None,
                            finish_reason=(data.get("done_reason") or "stop") if done else None,
                            usage=usage,
                            response_id=None,
                            created=None,
                            model=data.get("model") or model,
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
