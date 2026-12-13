"""Model discovery endpoint."""

from fastapi import APIRouter, Request

from app.schemas import ModelList
from app.services.chat import ChatCompletionService

router = APIRouter(prefix="/v1", tags=["models"])


@router.get("/models", response_model=ModelList)
async def list_models(request: Request) -> ModelList:
    """List the default model for every configured provider."""
    service: ChatCompletionService = request.app.state.chat_service
    return ModelList(data=service.list_models())
