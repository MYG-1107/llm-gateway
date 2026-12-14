"""Durable team-scoped idempotency and expiry tests."""

import asyncio
import hashlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.billing.errors import IdempotencyRequestInProgress
from app.billing.models import ModelPricing, UsageRecord
from app.billing.service import UsageBillingService, UsageReservation
from app.providers.errors import ProviderRateLimitError
from app.tenancy.models import Base, Team
from tests.fakes import FakeProvider, FakeRateLimiter


REQUEST_BODY = {
    "messages": [{"role": "user", "content": "Explain request idempotency."}],
    "max_tokens": 32,
}


def test_successful_idempotent_request_replays_without_provider_or_quota_reuse(
    client: TestClient,
    fake_provider: FakeProvider,
    fake_limiter: FakeRateLimiter,
) -> None:
    headers = {"Idempotency-Key": "client-request-2026-0001"}

    first = client.post(
        "/v1/chat/completions",
        json=REQUEST_BODY,
        headers=headers,
    )
    second = client.post(
        "/v1/chat/completions",
        json=REQUEST_BODY,
        headers=headers,
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == second.json()
    assert first.headers.get("Idempotency-Replayed") is None
    assert second.headers["Idempotency-Replayed"] == "true"
    assert fake_provider.complete_calls == 1
    assert len(fake_limiter.consumed) == 1


def test_reusing_key_with_different_payload_returns_conflict(
    client: TestClient,
    fake_provider: FakeProvider,
    fake_limiter: FakeRateLimiter,
) -> None:
    headers = {"Idempotency-Key": "client-request-payload-conflict"}
    first = client.post("/v1/chat/completions", json=REQUEST_BODY, headers=headers)
    changed_body = {
        "messages": [{"role": "user", "content": "A different question."}],
        "max_tokens": 32,
    }
    second = client.post(
        "/v1/chat/completions",
        json=changed_body,
        headers=headers,
    )

    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "idempotency_key_payload_mismatch"
    assert fake_provider.complete_calls == 1
    assert len(fake_limiter.consumed) == 1


def test_failed_request_key_cannot_trigger_a_second_provider_attempt(
    client: TestClient,
    fake_provider: FakeProvider,
) -> None:
    fake_provider.error = ProviderRateLimitError()
    headers = {"Idempotency-Key": "client-request-failed-0001"}

    first = client.post("/v1/chat/completions", json=REQUEST_BODY, headers=headers)
    calls_after_first_attempt = fake_provider.complete_calls
    second = client.post("/v1/chat/completions", json=REQUEST_BODY, headers=headers)

    assert first.status_code == 503
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "idempotency_key_already_used"
    # The gateway may make configured transient retries, but the keyed retry adds none.
    assert calls_after_first_attempt >= 1
    assert fake_provider.complete_calls == calls_after_first_attempt


def test_streaming_requests_reject_idempotency_keys(
    client: TestClient,
    fake_provider: FakeProvider,
    fake_limiter: FakeRateLimiter,
) -> None:
    response = client.post(
        "/v1/chat/completions",
        json={**REQUEST_BODY, "stream": True},
        headers={"Idempotency-Key": "streaming-not-supported"},
    )

    assert response.status_code == 400
    assert response.json()["detail"]["error"] == "idempotency_not_supported_for_streaming"
    assert fake_provider.complete_calls == 0
    assert not fake_limiter.consumed


def test_idempotency_key_rejects_whitespace_and_oversized_values(
    client: TestClient,
    fake_provider: FakeProvider,
) -> None:
    invalid_values = ["contains spaces", "x" * 256]
    for key in invalid_values:
        response = client.post(
            "/v1/chat/completions",
            json=REQUEST_BODY,
            headers={"Idempotency-Key": key},
        )
        assert response.status_code == 400
        assert response.json()["detail"]["error"] == "invalid_idempotency_key"

    assert fake_provider.complete_calls == 0


def test_idempotency_key_is_team_scoped(
    client: TestClient,
    fake_provider: FakeProvider,
) -> None:
    team_response = client.post(
        "/admin/v1/teams",
        headers={"X-Admin-Token": "admin-test-token"},
        json={"name": f"second-idempotency-team-{uuid4()}"},
    )
    assert team_response.status_code == 201
    second_team_id = team_response.json()["id"]
    key_response = client.post(
        f"/admin/v1/teams/{second_team_id}/api-keys",
        headers={"X-Admin-Token": "admin-test-token"},
        json={"name": "second-team-client"},
    )
    assert key_response.status_code == 201
    second_team_api_key = key_response.json()["api_key"]

    idempotency_headers = {"Idempotency-Key": "same-key-different-team"}
    first = client.post(
        "/v1/chat/completions",
        json=REQUEST_BODY,
        headers=idempotency_headers,
    )
    second = client.post(
        "/v1/chat/completions",
        json=REQUEST_BODY,
        headers={
            **idempotency_headers,
            "Authorization": f"Bearer {second_team_api_key}",
        },
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.headers.get("Idempotency-Replayed") is None
    assert fake_provider.complete_calls == 2


def test_pending_duplicate_returns_conflict_instead_of_reserving_twice() -> None:
    async def scenario() -> None:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        sessions = async_sessionmaker(engine, expire_on_commit=False)
        billing = UsageBillingService()
        team_id = None
        key_hash = hashlib.sha256(b"pending-client-key").hexdigest()
        fingerprint = hashlib.sha256(b"same-request").hexdigest()

        async with sessions() as session:
            team = Team(name=f"idempotency-pending-{uuid4()}")
            session.add(team)
            await session.flush()
            team_id = team.id
            session.add(
                ModelPricing(
                    provider="openai",
                    model="test-model",
                    input_price_per_million_usd=Decimal("1"),
                    output_price_per_million_usd=Decimal("2"),
                    is_active=True,
                )
            )
            await session.commit()

        async with sessions() as session:
            reservation = await billing.reserve(
                session,
                team_id=team_id,
                provider="openai",
                model="test-model",
                estimated_input_tokens=10,
                max_output_tokens=10,
                idempotency_key_hash=key_hash,
                request_fingerprint=fingerprint,
            )
            assert isinstance(reservation, UsageReservation)

        async with sessions() as session:
            pending = await session.scalar(
                select(UsageRecord).where(
                    UsageRecord.team_id == team_id,
                    UsageRecord.idempotency_key_hash == key_hash,
                )
            )
            assert pending is not None
            # A replay TTL must never free the key while its inference is still pending.
            pending.idempotency_expires_at = datetime.now(timezone.utc) - timedelta(
                seconds=1
            )
            await session.commit()

        async with sessions() as session:
            with pytest.raises(IdempotencyRequestInProgress):
                await billing.lookup_idempotency(
                    session,
                    team_id=team_id,
                    key_hash=key_hash,
                    request_fingerprint=fingerprint,
                )

        async with sessions() as session:
            still_pending = await session.scalar(
                select(UsageRecord).where(
                    UsageRecord.team_id == team_id,
                    UsageRecord.idempotency_key_hash == key_hash,
                )
            )
            assert still_pending is not None
            assert still_pending.status == "pending"

        await engine.dispose()

    asyncio.run(scenario())


def test_expired_idempotency_response_is_purged_and_key_can_be_reused() -> None:
    async def scenario() -> None:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        sessions = async_sessionmaker(engine, expire_on_commit=False)
        billing = UsageBillingService(idempotency_ttl_seconds=3600)
        team_id = None
        raw_key = "ephemeral-client-key"
        key_hash = hashlib.sha256(raw_key.encode("ascii")).hexdigest()
        fingerprint = hashlib.sha256(b"canonical-request").hexdigest()
        response_payload = {
            "id": "chatcmpl-cached",
            "object": "chat.completion",
            "created": 1_765_000_000,
            "model": "test-model",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "cached response"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 2,
                "completion_tokens": 1,
                "total_tokens": 3,
            },
        }

        async with sessions() as session:
            team = Team(name=f"idempotency-expiry-{uuid4()}")
            session.add(team)
            await session.flush()
            team_id = team.id
            session.add(
                ModelPricing(
                    provider="openai",
                    model="test-model",
                    input_price_per_million_usd=Decimal("1"),
                    output_price_per_million_usd=Decimal("2"),
                    is_active=True,
                )
            )
            await session.commit()

        async with sessions() as session:
            reservation = await billing.reserve(
                session,
                team_id=team_id,
                provider="openai",
                model="test-model",
                estimated_input_tokens=10,
                max_output_tokens=10,
                idempotency_key_hash=key_hash,
                request_fingerprint=fingerprint,
            )
            assert isinstance(reservation, UsageReservation)

        async with sessions() as session:
            await billing.settle_success(
                session,
                reservation=reservation,
                prompt_tokens=2,
                completion_tokens=1,
                latency_ms=5,
                response_payload=response_payload,
            )
            record = await session.scalar(
                select(UsageRecord).where(
                    UsageRecord.request_id == reservation.request_id
                )
            )
            assert record is not None
            record.idempotency_expires_at = datetime.now(timezone.utc) - timedelta(
                seconds=1
            )
            await session.commit()

        async with sessions() as session:
            replay = await billing.lookup_idempotency(
                session,
                team_id=team_id,
                key_hash=key_hash,
                request_fingerprint=fingerprint,
            )
            assert replay is None
            expired = await session.scalar(
                select(UsageRecord).where(
                    UsageRecord.request_id == reservation.request_id
                )
            )
            assert expired is not None
            assert expired.idempotency_key_hash is None
            assert expired.request_fingerprint is None
            assert expired.response_payload is None

        async with sessions() as session:
            new_reservation = await billing.reserve(
                session,
                team_id=team_id,
                provider="openai",
                model="test-model",
                estimated_input_tokens=10,
                max_output_tokens=10,
                idempotency_key_hash=key_hash,
                request_fingerprint=fingerprint,
            )
            assert isinstance(new_reservation, UsageReservation)
            assert new_reservation.request_id != reservation.request_id

        await engine.dispose()

    asyncio.run(scenario())
