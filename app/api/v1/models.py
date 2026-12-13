"""Model discovery endpoint."""

from fastapi import APIRouter, Request

from app.schemas import ModelCard, ModelList

router = APIRouter(prefix="/v1", tags=["models"])


@router.get("/models", response_model=ModelList)
async def list_models(request: Request) -> ModelList:
    """Expose the gateway's configured default model."""
    settings = request.app.state.settings
    return ModelList(
        data=[
            ModelCard(
                id=settings.openai_model,
                owned_by="openai",
            )
        ]
    )
