"""Provider-independent chat completion orchestration."""

from app.providers.base import ChatCompletionProvider
from app.schemas import ChatCompletionRequest, ChatCompletionResponse


class ChatCompletionService:
    """Apply gateway defaults and delegate to the selected provider."""

    def __init__(self, provider: ChatCompletionProvider, default_model: str) -> None:
        self.provider = provider
        self.default_model = default_model

    @property
    def is_ready(self) -> bool:
        return self.provider.is_configured

    async def complete(self, request: ChatCompletionRequest) -> ChatCompletionResponse:
        normalized_request = request.model_copy(
            update={"model": request.model or self.default_model}
        )
        return await self.provider.complete(normalized_request)
