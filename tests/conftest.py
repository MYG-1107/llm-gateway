"""Shared pytest fixtures with an isolated async SQLite tenant database."""

import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from decimal import Decimal

from app.billing.models import ModelPricing
from app.config import Settings
from app.main import create_app
from app.tenancy.models import Base
from tests.fakes import FakeProvider, FakeRateLimiter


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        openai_api_key="test-key",
        openai_model="test-model",
        admin_api_token="admin-test-token",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'gateway-test.db'}",
    )


@pytest.fixture
def fake_provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def fake_limiter() -> FakeRateLimiter:
    return FakeRateLimiter()


@pytest.fixture
def client(settings: Settings, fake_provider: FakeProvider, fake_limiter: FakeRateLimiter):
    engine = create_async_engine(settings.database_url)

    async def create_schema_and_seed_pricing() -> None:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        async with session_factory() as session:
            session.add(
                ModelPricing(
                    provider="openai",
                    model="test-model",
                    input_price_per_million_usd=Decimal("1.00000000"),
                    output_price_per_million_usd=Decimal("2.00000000"),
                    is_active=True,
                )
            )
            await session.commit()

    asyncio.run(create_schema_and_seed_pricing())
    asyncio.run(engine.dispose())
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    application = create_app(
        settings=settings,
        provider=fake_provider,
        session_factory=session_factory,
        rate_limiter=fake_limiter,
    )

    try:
        with TestClient(application) as test_client:
            team_response = test_client.post(
                "/admin/v1/teams",
                headers={"X-Admin-Token": "admin-test-token"},
                json={
                    "name": "test-team",
                    "requests_per_minute": 12,
                    "tokens_per_minute": 12000,
                },
            )
            assert team_response.status_code == 201
            team_id = team_response.json()["id"]

            key_response = test_client.post(
                f"/admin/v1/teams/{team_id}/api-keys",
                headers={"X-Admin-Token": "admin-test-token"},
                json={"name": "pytest-client"},
            )
            assert key_response.status_code == 201
            key_data = key_response.json()

            test_client.headers.update(
                {"Authorization": f"Bearer {key_data['api_key']}"}
            )
            test_client.team_id = team_id
            test_client.api_key_id = key_data["id"]
            test_client.api_key_value = key_data["api_key"]
            yield test_client
    finally:
        asyncio.run(engine.dispose())
