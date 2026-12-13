"""Provider contract used by the gateway service."""

from typing import Protocol

from app.schemas import ChatCompletionRequest, ChatCompletionResponse


class ChatCompletionProvider(Protocol):
    """Minimal asynchronous interface implemented by each model provider."""

    name: str

    @property
    def is_configured(self) -> bool:
        """Whether this provider has the credentials/configuration it needs."""

    async def complete(self, request: ChatCompletionRequest) -> ChatCompletionResponse:
        """Create a chat completion and return the normalized gateway schema."""

    async def aclose(self) -> None:
        """Release provider resources such as HTTP connection pools."""
