"""Fake provider for deterministic tests without network calls."""

from app.providers.errors import ProviderError
from app.schemas import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    CompletionChoice,
    CompletionChoiceMessage,
    TokenUsage,
)


class FakeProvider:
    name = "fake"

    def __init__(self, error: ProviderError | None = None) -> None:
        self.error = error
        self.last_request: ChatCompletionRequest | None = None
        self.closed = False

    @property
    def is_configured(self) -> bool:
        return True

    async def complete(self, request: ChatCompletionRequest) -> ChatCompletionResponse:
        self.last_request = request
        if self.error:
            raise self.error
        return ChatCompletionResponse(
            id="chatcmpl-test",
            created=1_735_689_600,
            model=request.model or "test-model",
            choices=[
                CompletionChoice(
                    index=0,
                    message=CompletionChoiceMessage(
                        role="assistant",
                        content="This is a deterministic test response.",
                    ),
                    finish_reason="stop",
                )
            ],
            usage=TokenUsage(prompt_tokens=10, completion_tokens=8, total_tokens=18),
        )

    async def aclose(self) -> None:
        self.closed = True
