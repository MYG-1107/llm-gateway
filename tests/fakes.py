"""Deterministic fake providers and rate limiter for tests."""

from collections.abc import AsyncIterator

from app.providers.base import ProviderStreamChunk
from app.providers.errors import ProviderError
from app.rate_limiting.base import RateLimitDecision
from app.schemas import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    CompletionChoice,
    CompletionChoiceMessage,
    TokenUsage,
)


class FakeProvider:
    name = "openai"

    def __init__(self, error: ProviderError | None = None) -> None:
        self.error = error
        self.last_request: ChatCompletionRequest | None = None
        self.complete_calls = 0
        self.response_override: ChatCompletionResponse | None = None
        self.stream_override: list[ProviderStreamChunk] | None = None
        self.closed = False

    @property
    def is_configured(self) -> bool:
        return True

    async def complete(self, request: ChatCompletionRequest) -> ChatCompletionResponse:
        self.complete_calls += 1
        self.last_request = request
        if self.error:
            raise self.error
        if self.response_override is not None:
            return self.response_override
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

    async def stream(
        self,
        request: ChatCompletionRequest,
    ) -> AsyncIterator[ProviderStreamChunk]:
        self.last_request = request
        if self.error:
            raise self.error
        if self.stream_override is not None:
            for chunk in self.stream_override:
                yield chunk
            return
        yield ProviderStreamChunk(content="This is a deterministic ")
        yield ProviderStreamChunk(content="test response.")
        yield ProviderStreamChunk(
            finish_reason="stop",
            usage=TokenUsage(prompt_tokens=10, completion_tokens=8, total_tokens=18),
            response_id="chatcmpl-test-stream",
            created=1_735_689_600,
            model=request.model or "test-model",
        )

    async def aclose(self) -> None:
        self.closed = True


class FakeRateLimiter:
    """Injectable quota fake that exposes reservation/refund calls to assertions."""

    def __init__(self) -> None:
        self.allowed = True
        self.retry_after_seconds = 7
        self.limit_type = "requests"
        self.consumed: list[dict] = []
        self.refunds: list[dict] = []
        self.closed = False

    async def consume(
        self,
        *,
        team_id: str,
        requests_per_minute: int,
        tokens_per_minute: int,
        estimated_tokens: int,
        api_key_id: str | None = None,
        api_key_requests_per_minute: int | None = None,
        api_key_tokens_per_minute: int | None = None,
    ) -> RateLimitDecision:
        self.consumed.append(
            {
                "team_id": team_id,
                "requests_per_minute": requests_per_minute,
                "tokens_per_minute": tokens_per_minute,
                "estimated_tokens": estimated_tokens,
                "api_key_id": api_key_id,
                "api_key_requests_per_minute": api_key_requests_per_minute,
                "api_key_tokens_per_minute": api_key_tokens_per_minute,
            }
        )
        return RateLimitDecision(
            allowed=self.allowed,
            retry_after_seconds=self.retry_after_seconds,
            limit_type=self.limit_type,
        )

    async def refund_tokens(
        self,
        *,
        team_id: str,
        tokens: int,
        tokens_per_minute: int,
        api_key_id: str | None = None,
        api_key_tokens_per_minute: int | None = None,
    ) -> None:
        self.refunds.append(
            {
                "team_id": team_id,
                "tokens": tokens,
                "tokens_per_minute": tokens_per_minute,
                "api_key_id": api_key_id,
                "api_key_tokens_per_minute": api_key_tokens_per_minute,
            }
        )

    async def ping(self) -> bool:
        return True

    async def aclose(self) -> None:
        self.closed = True
