"""PostgreSQL concurrency checks for team-wide budget reservation locking."""

import asyncio
import os
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.billing.errors import TeamBudgetExceeded
from app.billing.models import BudgetWindow, ModelPricing, UsageRecord
from app.billing.service import UsageBillingService, UsageReservation
from app.tenancy.models import Base, Team


POSTGRES_TEST_URL = os.getenv("POSTGRES_TEST_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set POSTGRES_TEST_URL to run PostgreSQL concurrency integration tests.",
)


def test_concurrent_reservations_cannot_exceed_team_budget() -> None:
    async def scenario() -> None:
        engine = create_async_engine(
            POSTGRES_TEST_URL,
            pool_size=6,
            max_overflow=4,
            connect_args={"timeout": 10, "command_timeout": 30},
        )
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.drop_all)
                await connection.run_sync(Base.metadata.create_all)

            sessions = async_sessionmaker(engine, expire_on_commit=False)
            team_id = str(uuid4())
            async with sessions() as session:
                team = Team(
                    id=team_id,
                    name=f"concurrent-budget-{uuid4()}",
                    daily_budget_usd=Decimal("0.015"),
                    monthly_budget_usd=Decimal("0.015"),
                )
                session.add(team)
                session.add(
                    ModelPricing(
                        provider="openai",
                        model="concurrency-model",
                        input_price_per_million_usd=Decimal("1"),
                        output_price_per_million_usd=Decimal("2"),
                        is_active=True,
                    )
                )
                await session.commit()

            billing = UsageBillingService(reservation_ttl_seconds=600)

            reservation_slots = asyncio.Semaphore(6)

            async def reserve_once() -> bool:
                async with reservation_slots, sessions() as session:
                    try:
                        result = await billing.reserve(
                            session,
                            team_id=team_id,
                            provider="openai",
                            model="concurrency-model",
                            estimated_input_tokens=500,
                            max_output_tokens=500,
                        )
                        assert isinstance(result, UsageReservation)
                        return True
                    except TeamBudgetExceeded:
                        await session.rollback()
                        return False

            outcomes = await asyncio.wait_for(
                asyncio.gather(*(reserve_once() for _ in range(24))),
                timeout=60,
            )
            assert sum(outcomes) == 10

            async with sessions() as session:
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
                pending_count = await session.scalar(
                    select(func.count()).select_from(UsageRecord).where(
                        UsageRecord.team_id == team_id,
                        UsageRecord.status == "pending",
                    )
                )

                assert daily is not None
                assert monthly is not None
                assert Decimal(daily.reserved_amount_usd) == Decimal("0.015000")
                assert Decimal(monthly.reserved_amount_usd) == Decimal("0.015000")
                assert pending_count == 10
        finally:
            await engine.dispose()

    asyncio.run(scenario())
