"""Recovery tests for expired budget reservations."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.billing.models import BudgetWindow, ModelPricing, UsageRecord
from app.billing.service import UsageBillingService
from app.tenancy.models import Base, Team


def test_expired_reservation_is_released_on_next_team_reservation() -> None:
    async def scenario() -> None:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        sessions = async_sessionmaker(engine, expire_on_commit=False)
        now = datetime.now(timezone.utc)
        day_start = now.date()
        month_start = day_start.replace(day=1)
        stale_reserved = Decimal("0.01000000")

        async with sessions() as session:
            team = Team(
                name=f"ttl-test-{uuid4()}",
                daily_budget_usd=Decimal("1.00"),
                monthly_budget_usd=Decimal("10.00"),
            )
            session.add(team)
            await session.flush()

            session.add(
                ModelPricing(
                    provider="fake",
                    model="ttl-model",
                    input_price_per_million_usd=Decimal("1"),
                    output_price_per_million_usd=Decimal("2"),
                    is_active=True,
                )
            )
            session.add_all(
                [
                    BudgetWindow(
                        team_id=team.id,
                        period_type="daily",
                        period_start=day_start,
                        reserved_amount_usd=stale_reserved,
                        spent_amount_usd=Decimal("0"),
                    ),
                    BudgetWindow(
                        team_id=team.id,
                        period_type="monthly",
                        period_start=month_start,
                        reserved_amount_usd=stale_reserved,
                        spent_amount_usd=Decimal("0"),
                    ),
                    UsageRecord(
                        request_id=str(uuid4()),
                        team_id=team.id,
                        provider="fake",
                        model="ttl-model",
                        status="pending",
                        prompt_tokens=0,
                        completion_tokens=0,
                        input_price_per_million_usd=Decimal("1"),
                        output_price_per_million_usd=Decimal("2"),
                        reserved_cost_usd=stale_reserved,
                        actual_cost_usd=Decimal("0"),
                        daily_period_start=day_start,
                        monthly_period_start=month_start,
                        created_at=now - timedelta(minutes=20),
                        reservation_expires_at=now - timedelta(minutes=10),
                    ),
                ]
            )
            await session.commit()
            team_id = team.id

        async with sessions() as session:
            billing = UsageBillingService(reservation_ttl_seconds=600)
            reservation = await billing.reserve(
                session,
                team_id=team_id,
                provider="fake",
                model="ttl-model",
                estimated_input_tokens=10,
                max_output_tokens=10,
            )
            assert reservation.reserved_cost_usd == Decimal("0.00003000")

        async with sessions() as session:
            expired = await session.scalar(
                select(UsageRecord).where(
                    UsageRecord.team_id == team_id,
                    UsageRecord.error_code == "reservation_expired",
                )
            )
            daily = await session.scalar(
                select(BudgetWindow).where(
                    BudgetWindow.team_id == team_id,
                    BudgetWindow.period_type == "daily",
                )
            )
            monthly = await session.scalar(
                select(BudgetWindow).where(
                    BudgetWindow.team_id == team_id,
                    BudgetWindow.period_type == "monthly",
                )
            )

            assert expired is not None
            assert expired.status == "failed"
            assert daily is not None
            assert monthly is not None
            assert daily.reserved_amount_usd == Decimal("0.00003000")
            assert monthly.reserved_amount_usd == Decimal("0.00003000")

        await engine.dispose()

    asyncio.run(scenario())
