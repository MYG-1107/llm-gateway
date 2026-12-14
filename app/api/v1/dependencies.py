"""FastAPI dependency providers for gateway and tenancy services."""

from collections.abc import AsyncIterator
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.chat import ChatCompletionService
from app.tenancy.context import TeamContext
from app.tenancy.models import ApiKey, Team
from app.tenancy.security import hash_api_key


bearer_scheme = HTTPBearer(auto_error=False)


def get_chat_service(request: Request) -> ChatCompletionService:
    return request.app.state.chat_service


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield one request-scoped async database session."""
    async with request.app.state.session_factory() as session:
        yield session


async def get_current_team(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session: AsyncSession = Depends(get_db_session),
) -> TeamContext:
    """Authenticate a gateway API key and resolve its active team."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A valid gateway API key is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    digest = hash_api_key(credentials.credentials)
    result = await session.execute(
        select(ApiKey, Team)
        .join(Team, ApiKey.team_id == Team.id)
        .where(ApiKey.key_hash == digest)
    )
    record = result.one_or_none()
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A valid gateway API key is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    api_key, team = record
    now = datetime.now(timezone.utc)
    expires_at = api_key.expires_at
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    if (
        not api_key.is_active
        or not team.is_active
        or (expires_at is not None and expires_at <= now)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This gateway API key is inactive or expired.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    api_key.last_used_at = now
    await session.commit()
    return TeamContext(
        id=team.id,
        name=team.name,
        requests_per_minute=team.requests_per_minute,
        tokens_per_minute=team.tokens_per_minute,
        allowed_providers=(
            tuple(team.allowed_providers) if team.allowed_providers is not None else None
        ),
        allowed_models=(tuple(team.allowed_models) if team.allowed_models is not None else None),
        max_prompt_tokens=team.max_prompt_tokens,
        max_completion_tokens=team.max_completion_tokens,
        max_context_tokens=team.max_context_tokens,
        allow_streaming=team.allow_streaming,
        allow_tool_calling=team.allow_tool_calling,
        allow_structured_outputs=team.allow_structured_outputs,
        allow_response_cache=team.allow_response_cache,
    )
