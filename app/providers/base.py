"""Provider contract used by the gateway service."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

from app.schemas import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    TokenUsage,
    ToolCallDelta,
)


@dataclass(frozen=True, slots=True)
class ProviderStreamChunk:
    """One normalized provider streaming event."""

    content: str | None = None
    tool_calls: list[ToolCallDelta] | None = None
    finish_reason: str | None = None
    usage: TokenUsage | None = None
    response_id: str | None = None
    created: int | None = None
    model: str | None = None
    provider: str | None = None


class ChatCompletionProvider(Protocol):
    """Minimal asynchronous interface implemented by each model provider."""

    name: str

    @property
    def is_configured(self) -> bool:
        """Whether this provider has the credentials/configuration it needs."""

    async def complete(self, request: ChatCompletionRequest) -> ChatCompletionResponse:
        """Create a chat completion and return the normalized gateway schema."""

    def stream(self, request: ChatCompletionRequest) -> AsyncIterator[ProviderStreamChunk]:
        """Stream normalized text/tool-call deltas and a final provider usage event."""

    async def aclose(self) -> None:
        """Release provider resources such as HTTP connection pools."""
