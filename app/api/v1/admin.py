"""Administrative endpoints for team and API-key provisioning."""

import secrets
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.dependencies import get_db_session
from app.tenancy.models import ApiKey, Team
from app.tenancy.schemas import (
    ApiKeyCreateRequest,
    ApiKeyCreatedResponse,
    ApiKeyRevokedResponse,
    TeamCreateRequest,
    TeamResponse,
    TeamPolicyUpdateRequest,
    TeamUsagePolicyUpdateRequest,
)
from app.tenancy.security import (
    api_key_display_prefix,
    generate_api_key,
    hash_api_key,
)

router = APIRouter(prefix="/admin/v1", tags=["administration"])


async def verify_admin_token(
    request: Request,
    x_admin_token: str | None = Header(default=None),
) -> None:
    settings = request.app.state.settings
    configured = (
        settings.admin_api_token.get_secret_value()
        if settings.admin_api_token
        else ""
    )
    if not configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Administrative API is disabled until ADMIN_API_TOKEN is configured.",
        )
    if not x_admin_token or not secrets.compare_digest(x_admin_token, configured):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid administrative token.",
        )


@router.post(
    "/teams",
    response_model=TeamResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_admin_token)],
)
async def create_team(
    payload: TeamCreateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> Team:
    """Create a team and its independent rate-limit policy."""
    team = Team(
        name=payload.name,
        requests_per_minute=payload.requests_per_minute,
        tokens_per_minute=payload.tokens_per_minute,
        daily_budget_usd=payload.daily_budget_usd,
        monthly_budget_usd=payload.monthly_budget_usd,
        allowed_providers=payload.allowed_providers,
        allowed_models=payload.allowed_models,
        max_prompt_tokens=payload.max_prompt_tokens,
        max_completion_tokens=payload.max_completion_tokens,
        max_context_tokens=payload.max_context_tokens,
        allow_streaming=payload.allow_streaming,
        allow_tool_calling=payload.allow_tool_calling,
        allow_structured_outputs=payload.allow_structured_outputs,
        allow_response_cache=payload.allow_response_cache,
    )
    session.add(team)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A team with this name already exists.",
        ) from exc
    await session.refresh(team)
    return team


@router.post(
    "/teams/{team_id}/api-keys",
    response_model=ApiKeyCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_admin_token)],
)
async def create_api_key(
    team_id: str,
    payload: ApiKeyCreateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ApiKeyCreatedResponse:
    """Create a key and reveal its plaintext value exactly once."""
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found.")

    expires_at = payload.expires_at
    if expires_at is not None:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= datetime.now(timezone.utc):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="API key expiry must be in the future.",
            )

    plaintext_key = generate_api_key()
    key_record = ApiKey(
        team_id=team_id,
        name=payload.name,
        key_prefix=api_key_display_prefix(plaintext_key),
        key_hash=hash_api_key(plaintext_key),
        expires_at=expires_at,
    )
    session.add(key_record)
    await session.commit()
    await session.refresh(key_record)

    return ApiKeyCreatedResponse(
        id=key_record.id,
        team_id=key_record.team_id,
        name=key_record.name,
        key_prefix=key_record.key_prefix,
        api_key=plaintext_key,
        created_at=key_record.created_at,
        expires_at=key_record.expires_at,
    )


@router.delete(
    "/api-keys/{api_key_id}",
    response_model=ApiKeyRevokedResponse,
    dependencies=[Depends(verify_admin_token)],
)
async def revoke_api_key(
    api_key_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> ApiKeyRevokedResponse:
    """Immediately disable an API key without deleting its audit record."""
    key_record = await session.get(ApiKey, api_key_id)
    if key_record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="API key not found.",
        )
    key_record.is_active = False
    await session.commit()
    return ApiKeyRevokedResponse(id=key_record.id, is_active=key_record.is_active)




@router.get(
    "/teams/{team_id}/provider-policy",
    response_model=TeamResponse,
    dependencies=[Depends(verify_admin_token)],
)
async def get_team_provider_policy(
    team_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> Team:
    """Return a team's current provider and model restrictions."""
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found.")
    return team


@router.patch(
    "/teams/{team_id}/provider-policy",
    response_model=TeamResponse,
    dependencies=[Depends(verify_admin_token)],
)
async def update_team_provider_policy(
    team_id: str,
    payload: TeamPolicyUpdateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> Team:
    """Update tenant allowlists. Null clears a restriction; an empty list denies all."""
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found.")
    supplied = payload.model_fields_set
    if "allowed_providers" in supplied:
        team.allowed_providers = payload.allowed_providers
    if "allowed_models" in supplied:
        team.allowed_models = payload.allowed_models
    await session.commit()
    await session.refresh(team)
    return team




@router.get(
    "/teams/{team_id}/usage-policy",
    response_model=TeamResponse,
    dependencies=[Depends(verify_admin_token)],
)
async def get_team_usage_policy(
    team_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> Team:
    """Return a team's token ceilings and feature permissions."""
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found.")
    return team


@router.patch(
    "/teams/{team_id}/usage-policy",
    response_model=TeamResponse,
    dependencies=[Depends(verify_admin_token)],
)
async def update_team_usage_policy(
    team_id: str,
    payload: TeamUsagePolicyUpdateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> Team:
    """Update per-team token ceilings and feature permissions."""
    team = await session.scalar(select(Team).where(Team.id == team_id).with_for_update())
    if team is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found.")
    for field in (
        "max_prompt_tokens",
        "max_completion_tokens",
        "max_context_tokens",
        "allow_streaming",
        "allow_tool_calling",
        "allow_structured_outputs",
        "allow_response_cache",
    ):
        value = getattr(payload, field)
        if field in payload.model_fields_set and value is not None:
            setattr(team, field, value)
    await session.commit()
    await session.refresh(team)
    return team


@router.get(
    "/provider-health",
    dependencies=[Depends(verify_admin_token)],
)
async def provider_health(request: Request) -> dict:
    """Expose provider configuration and circuit state to administrators."""
    return await request.app.state.chat_service.provider_health()
