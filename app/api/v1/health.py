"""Liveness and readiness probes."""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import text

from app.api.v1.dependencies import get_chat_service
from app.services.chat import ChatCompletionService

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Indicate that the process and event loop are responding."""
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness(
    request: Request,
    service: ChatCompletionService = Depends(get_chat_service),
) -> dict[str, str]:
    """Check provider configuration and mandatory backing-service connectivity."""
    if not service.is_ready:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "status": "not_ready",
                "reason": "provider_not_configured",
            },
        )

    try:
        async with request.app.state.session_factory() as session:
            await session.execute(text("SELECT 1"))
        redis_ready = await request.app.state.rate_limiter.ping()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"status": "not_ready", "reason": "dependency_unavailable"},
        ) from exc

    if not redis_ready:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"status": "not_ready", "reason": "redis_unavailable"},
        )
    return {
        "status": "ready",
        "provider": service.provider.name,
        "database": "ready",
        "rate_limiter": "ready",
    }
