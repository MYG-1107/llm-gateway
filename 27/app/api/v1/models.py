"""Authenticated model discovery endpoint."""

from fastapi import APIRouter, Depends

from app.api.v1.dependencies import get_chat_service, get_current_team
from app.schemas import ModelList
from app.services.chat import ChatCompletionService
from app.tenancy.context import TeamContext

router = APIRouter(prefix="/v1", tags=["models"])


@router.get("/models", response_model=ModelList)
async def list_models(
    service: ChatCompletionService = Depends(get_chat_service),
    _team: TeamContext = Depends(get_current_team),
) -> ModelList:
    """List available configured models for an authenticated team."""
    return ModelList(data=service.list_models())
