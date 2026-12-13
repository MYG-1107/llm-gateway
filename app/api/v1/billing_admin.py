"""Administrative model pricing, team budget, and usage reporting endpoints."""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.admin import verify_admin_token
from app.api.v1.dependencies import get_db_session
from app.billing.models import ModelPricing, UsageRecord
from app.billing.schemas import (
    ModelPricingResponse,
    ModelPricingUpsertRequest,
    TeamBudgetResponse,
    TeamBudgetUpdateRequest,
    TeamUsageReport,
    TeamUsageSummary,
    UsageRecordResponse,
)
from app.tenancy.models import Team

router = APIRouter(
    prefix="/admin/v1",
    tags=["billing and usage"],
    dependencies=[Depends(verify_admin_token)],
)


@router.put("/model-pricing", response_model=ModelPricingResponse)
async def upsert_model_pricing(
    payload: ModelPricingUpsertRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ModelPricing:
    """Create or update the cost per million input/output tokens for a model."""
    pricing = await session.scalar(
        select(ModelPricing)
        .where(
            ModelPricing.provider == payload.provider,
            ModelPricing.model == payload.model,
        )
        .with_for_update()
    )
    if pricing is None:
        pricing = ModelPricing(
            provider=payload.provider,
            model=payload.model,
            input_price_per_million_usd=payload.input_price_per_million_usd,
            output_price_per_million_usd=payload.output_price_per_million_usd,
            is_active=payload.is_active,
        )
        session.add(pricing)
    else:
        pricing.input_price_per_million_usd = payload.input_price_per_million_usd
        pricing.output_price_per_million_usd = payload.output_price_per_million_usd
        pricing.is_active = payload.is_active
        pricing.updated_at = datetime.now(timezone.utc)

    await session.commit()
    await session.refresh(pricing)
    return pricing


@router.get("/model-pricing", response_model=list[ModelPricingResponse])
async def list_model_pricing(
    session: AsyncSession = Depends(get_db_session),
) -> list[ModelPricing]:
    """List configured provider/model prices."""
    result = await session.scalars(
        select(ModelPricing).order_by(ModelPricing.provider, ModelPricing.model)
    )
    return list(result.all())


@router.patch(
    "/teams/{team_id}/budgets",
    response_model=TeamBudgetResponse,
)
async def update_team_budgets(
    team_id: str,
    payload: TeamBudgetUpdateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> TeamBudgetResponse:
    """Update or clear daily and monthly USD spending limits."""
    team = await session.scalar(
        select(Team).where(Team.id == team_id).with_for_update()
    )
    if team is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found.")

    supplied = payload.model_fields_set
    if "daily_budget_usd" in supplied:
        team.daily_budget_usd = payload.daily_budget_usd
    if "monthly_budget_usd" in supplied:
        team.monthly_budget_usd = payload.monthly_budget_usd
    await session.commit()
    await session.refresh(team)
    return TeamBudgetResponse(
        team_id=team.id,
        daily_budget_usd=team.daily_budget_usd,
        monthly_budget_usd=team.monthly_budget_usd,
    )


@router.get(
    "/teams/{team_id}/usage",
    response_model=TeamUsageReport,
)
async def get_team_usage(
    team_id: str,
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    session: AsyncSession = Depends(get_db_session),
) -> TeamUsageReport:
    """Return request-level usage plus cost/token totals for an inclusive date range."""
    team = await session.get(Team, team_id)
    if team is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Team not found.")

    today = datetime.now(timezone.utc).date()
    range_end = end_date or today
    range_start = start_date or (range_end - timedelta(days=29))
    if range_start > range_end:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="start_date must be on or before end_date.",
        )

    start_at = datetime.combine(range_start, time.min, tzinfo=timezone.utc)
    end_at = datetime.combine(range_end + timedelta(days=1), time.min, tzinfo=timezone.utc)
    query = (
        select(UsageRecord)
        .where(
            UsageRecord.team_id == team_id,
            UsageRecord.created_at >= start_at,
            UsageRecord.created_at < end_at,
        )
        .order_by(UsageRecord.created_at.desc())
    )
    rows = list((await session.scalars(query)).all())

    successful = [row for row in rows if row.status == "succeeded"]
    failed_count = sum(row.status == "failed" for row in rows)
    prompt_tokens = sum(row.prompt_tokens for row in rows)
    completion_tokens = sum(row.completion_tokens for row in rows)
    actual_cost = sum(
        (Decimal(row.actual_cost_usd) for row in rows),
        start=Decimal("0"),
    )
    pending_reserved = sum(
        (
            Decimal(row.reserved_cost_usd)
            for row in rows
            if row.status == "pending"
        ),
        start=Decimal("0"),
    )

    summary = TeamUsageSummary(
        team_id=team_id,
        period_start=range_start,
        period_end=range_end,
        request_count=len(rows),
        successful_requests=len(successful),
        failed_requests=failed_count,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        actual_cost_usd=actual_cost,
        pending_reserved_cost_usd=pending_reserved,
    )
    records = [
        UsageRecordResponse(
            id=row.id,
            request_id=row.request_id,
            provider=row.provider,
            model=row.model,
            status=row.status,
            prompt_tokens=row.prompt_tokens,
            completion_tokens=row.completion_tokens,
            total_tokens=row.prompt_tokens + row.completion_tokens,
            reserved_cost_usd=row.reserved_cost_usd,
            actual_cost_usd=row.actual_cost_usd,
            latency_ms=row.latency_ms,
            error_code=row.error_code,
            created_at=row.created_at,
            completed_at=row.completed_at,
        )
        for row in rows[:100]
    ]
    return TeamUsageReport(summary=summary, records=records)
