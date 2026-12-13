"""Database-backed route-cost estimate tests for lowest-cost routing."""

import asyncio
from decimal import Decimal

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1.chat import estimate_route_costs
from app.billing.models import ModelPricing
from app.config import Settings
from app.services.chat import ChatCompletionService, ProviderRoute
from app.tenancy.models import Base
from tests.fakes import FakeProvider


def test_route_cost_estimates_use_active_prices_and_token_envelope() -> None:
    async def scenario() -> dict[tuple[str, str], Decimal]:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            async with sessions() as session:
                session.add_all(
                    [
                        ModelPricing(
                            provider="openai",
                            model="primary-model",
                            input_price_per_million_usd=Decimal("1"),
                            output_price_per_million_usd=Decimal("2"),
                            is_active=True,
                        ),
                        ModelPricing(
                            provider="anthropic",
                            model="fallback-model",
                            input_price_per_million_usd=Decimal("10"),
                            output_price_per_million_usd=Decimal("20"),
                            is_active=True,
                        ),
                        ModelPricing(
                            provider="ollama",
                            model="inactive-model",
                            input_price_per_million_usd=Decimal("0"),
                            output_price_per_million_usd=Decimal("0"),
                            is_active=False,
                        ),
                    ]
                )
                await session.commit()
                routes = [
                    ProviderRoute(provider="openai", model="primary-model"),
                    ProviderRoute(provider="anthropic", model="fallback-model"),
                    ProviderRoute(provider="ollama", model="inactive-model"),
                ]
                return await estimate_route_costs(
                    session,
                    routes,
                    estimated_input_tokens=10,
                    max_output_tokens=10,
                )
        finally:
            await engine.dispose()

    costs = asyncio.run(scenario())
    assert costs[("openai", "primary-model")] == Decimal("0.00003000")
    assert costs[("anthropic", "fallback-model")] == Decimal("0.00030000")
    assert ("ollama", "inactive-model") not in costs


def test_routing_strategy_defaults_to_priority_and_rejects_unknown_values() -> None:
    import pytest
    from pydantic import ValidationError

    defaults = Settings(_env_file=None)
    assert defaults.routing_strategy == "priority"
    assert defaults.routing_failure_ewma_alpha == 0.2
    assert defaults.routing_observation_ttl_seconds == 3600
    with pytest.raises(ValidationError):
        Settings(_env_file=None, routing_strategy="random")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, routing_observation_ttl_seconds=30)


def test_priority_strategy_does_not_reorder_routes() -> None:
    primary = FakeProvider()
    fallback = FakeProvider()
    fallback.name = "anthropic"
    service = ChatCompletionService(
        provider=primary,
        default_model="primary-model",
        providers={"openai": primary, "anthropic": fallback},
        default_provider="openai",
        default_models={"openai": "primary-model", "anthropic": "fallback-model"},
        fallback_providers=["anthropic"],
    )
    routes = [
        ProviderRoute(provider="openai", model="primary-model"),
        ProviderRoute(provider="anthropic", model="fallback-model"),
    ]
    assert asyncio.run(service.order_routes(routes)) == routes
