"""Chat-completion endpoint."""

from fastapi import APIRouter, Depends

from app.api.v1.dependencies import get_chat_service
from app.schemas import ChatCompletionRequest, ChatCompletionResponse
from app.services.chat import ChatCompletionService

router = APIRouter(prefix="/v1", tags=["chat"])


@router.post("/chat/completions", response_model=ChatCompletionResponse)
async def create_chat_completion(
    payload: ChatCompletionRequest,
    service: ChatCompletionService = Depends(get_chat_service),
) -> ChatCompletionResponse:
    """Create a chat completion through the configured provider."""
    return await service.complete(payload)
