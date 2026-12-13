"""Persistent usage, pricing, and budget enforcement API tests."""

from decimal import Decimal

from tests.fakes import FakeProvider, FakeRateLimiter


ADMIN_HEADERS = {"X-Admin-Token": "admin-test-token"}


def test_successful_request_persists_actual_usage_and_cost(
    client,
    fake_provider: FakeProvider,
) -> None:
    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "Hello"}],
            "max_tokens": 32,
        },
    )

    assert response.status_code == 200
    assert fake_provider.last_request is not None

    # Updating a list price must not rewrite the rate snapshot on this completed request.
    price_update = client.put(
        "/admin/v1/model-pricing",
        headers=ADMIN_HEADERS,
        json={
            "provider": "openai",
            "model": "test-model",
            "input_price_per_million_usd": "99",
            "output_price_per_million_usd": "99",
            "is_active": True,
        },
    )
    assert price_update.status_code == 200

    report = client.get(
        f"/admin/v1/teams/{client.team_id}/usage",
        headers=ADMIN_HEADERS,
    )
    assert report.status_code == 200
    body = report.json()
    assert body["summary"]["request_count"] == 1
    assert body["summary"]["successful_requests"] == 1
    assert body["summary"]["prompt_tokens"] == 10
    assert body["summary"]["completion_tokens"] == 8
    assert Decimal(body["summary"]["actual_cost_usd"]) == Decimal("0.00002600")
    assert body["records"][0]["status"] == "succeeded"
    assert body["records"][0]["provider"] == "openai"
    assert body["records"][0]["model"] == "test-model"


def test_daily_budget_blocks_inference_before_provider_call(
    client,
    fake_provider: FakeProvider,
    fake_limiter: FakeRateLimiter,
) -> None:
    budget_response = client.patch(
        f"/admin/v1/teams/{client.team_id}/budgets",
        headers=ADMIN_HEADERS,
        json={"daily_budget_usd": "0"},
    )
    assert budget_response.status_code == 200

    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "Hello"}],
            "max_tokens": 32,
        },
    )

    assert response.status_code == 429
    assert response.json()["error"]["code"] == "team_budget_exceeded"
    assert fake_provider.last_request is None
    assert fake_limiter.refunds[-1]["tokens"] > 0


def test_monthly_budget_blocks_inference(client, fake_provider: FakeProvider) -> None:
    budget_response = client.patch(
        f"/admin/v1/teams/{client.team_id}/budgets",
        headers=ADMIN_HEADERS,
        json={"monthly_budget_usd": "0"},
    )
    assert budget_response.status_code == 200

    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "Hello"}],
            "max_tokens": 32,
        },
    )

    assert response.status_code == 429
    assert response.json()["error"]["code"] == "team_budget_exceeded"
    assert fake_provider.last_request is None


def test_unknown_model_price_fails_closed(client, fake_provider: FakeProvider) -> None:
    response = client.post(
        "/v1/chat/completions",
        json={
            "model": "unpriced-model",
            "messages": [{"role": "user", "content": "Hello"}],
            "max_tokens": 32,
        },
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "model_pricing_not_configured"
    assert fake_provider.last_request is None


def test_provider_failure_is_persisted_without_spend(
    client,
    fake_provider: FakeProvider,
) -> None:
    from app.providers.errors import ProviderRateLimitError

    fake_provider.error = ProviderRateLimitError()
    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "Hello"}],
            "max_tokens": 32,
        },
    )
    assert response.status_code == 503

    report = client.get(
        f"/admin/v1/teams/{client.team_id}/usage",
        headers=ADMIN_HEADERS,
    )
    body = report.json()
    assert body["summary"]["request_count"] == 1
    assert body["summary"]["failed_requests"] == 1
    assert Decimal(body["summary"]["actual_cost_usd"]) == Decimal("0")


def test_admin_can_update_model_pricing(client) -> None:
    response = client.put(
        "/admin/v1/model-pricing",
        headers=ADMIN_HEADERS,
        json={
            "provider": "openai",
            "model": "test-model",
            "input_price_per_million_usd": "3.5",
            "output_price_per_million_usd": "7.25",
            "is_active": True,
        },
    )

    assert response.status_code == 200
    assert Decimal(response.json()["input_price_per_million_usd"]) == Decimal("3.50000000")
    assert Decimal(response.json()["output_price_per_million_usd"]) == Decimal("7.25000000")


def test_admin_can_clear_a_team_budget(client) -> None:
    set_response = client.patch(
        f"/admin/v1/teams/{client.team_id}/budgets",
        headers=ADMIN_HEADERS,
        json={"daily_budget_usd": "10", "monthly_budget_usd": "100"},
    )
    assert set_response.status_code == 200

    clear_response = client.patch(
        f"/admin/v1/teams/{client.team_id}/budgets",
        headers=ADMIN_HEADERS,
        json={"daily_budget_usd": None},
    )

    assert clear_response.status_code == 200
    assert clear_response.json()["daily_budget_usd"] is None
    assert clear_response.json()["monthly_budget_usd"] == "100.000000"




def test_routed_reservation_uses_highest_candidate_and_settles_actual_provider() -> None:
    import asyncio

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.billing.models import ModelPricing, UsageRecord
    from app.billing.service import UsageBillingService
    from app.tenancy.models import Base, Team

    async def run():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)

            session_factory = async_sessionmaker(engine, expire_on_commit=False)
            async with session_factory() as session:
                team = Team(
                    name="fallback-billing-test",
                    requests_per_minute=60,
                    tokens_per_minute=60000,
                )
                session.add(team)
                session.add_all(
                    [
                        ModelPricing(
                            provider="openai",
                            model="test-model",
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
                    ]
                )
                await session.commit()

                billing = UsageBillingService()
                reservation = await billing.reserve(
                    session,
                    team_id=team.id,
                    provider="openai",
                    model="test-model",
                    estimated_input_tokens=10,
                    max_output_tokens=10,
                    routing_candidates=[
                        ("openai", "test-model"),
                        ("anthropic", "fallback-model"),
                    ],
                )
                assert reservation.reserved_cost_usd == Decimal("0.00030000")

                actual_cost = await billing.settle_success(
                    session,
                    reservation=reservation,
                    prompt_tokens=10,
                    completion_tokens=8,
                    latency_ms=120,
                    provider="anthropic",
                    model="fallback-model",
                )
                usage = await session.scalar(
                    select(UsageRecord).where(
                        UsageRecord.request_id == reservation.request_id
                    )
                )
                return actual_cost, usage
        finally:
            await engine.dispose()

    actual_cost, usage = asyncio.run(run())
    assert actual_cost == Decimal("0.00026000")
    assert usage.provider == "anthropic"
    assert usage.model == "fallback-model"
    assert Decimal(usage.input_price_per_million_usd) == Decimal("10.00000000")
    assert Decimal(usage.output_price_per_million_usd) == Decimal("20.00000000")
