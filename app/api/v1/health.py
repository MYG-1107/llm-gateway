"""Liveness and readiness probes."""

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.v1.dependencies import get_chat_service
from app.services.chat import ChatCompletionService

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Indicate that the process and event loop are responding."""
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness(
    service: ChatCompletionService = Depends(get_chat_service),
) -> dict[str, str]:
    """Indicate whether the configured default provider can accept requests."""
    if not service.is_ready:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "status": "not_ready",
                "reason": "provider_not_configured",
            },
        )
    return {"status": "ready", "provider": service.provider.name}
