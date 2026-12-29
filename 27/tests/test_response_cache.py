"""Team-isolated response-cache behavior and accounting tests."""

import asyncio

from fastapi.testclient import TestClient

from app.cache.redis_response_cache import RedisResponseCache
from app.cache.response import CachedCompletion
from app.schemas import ChatCompletionRequest
from tests.fakes import FakeProvider, FakeRateLimiter


REQUEST_BODY = {
    "messages": [{"role": "user", "content": "Explain exact response caching."}],
    "max_tokens": 32,
    "temperature": 0,
}


class MemoryResponseCache:
    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], CachedCompletion] = {}
        self.fail_get = False
        self.fail_set = False

    async def get(self, *, team_id: str, fingerprint: str):
        if self.fail_get:
            raise ConnectionError("simulated Redis read outage")
        return self.entries.get((team_id, fingerprint))

    async def set(self, *, team_id: str, fingerprint: str, provider: str, response) -> bool:
        if self.fail_set:
            raise ConnectionError("simulated Redis write outage")
        self.entries[(team_id, fingerprint)] = CachedCompletion(
            provider=provider,
            response=response,
        )
        return True


class MemoryRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.expiries: dict[str, int] = {}

    async def get(self, key: str):
        return self.values.get(key)

    async def set(self, key: str, value: str, *, ex: int):
        self.values[key] = value
        self.expiries[key] = ex
        return True

    async def delete(self, key: str):
        self.values.pop(key, None)
        return 1


def attach_cache(client: TestClient) -> MemoryResponseCache:
    cache = MemoryResponseCache()
    client.app.state.response_cache = cache
    return cache


def test_identical_request_hits_cache_without_provider_call_and_records_zero_cost_usage(
    client: TestClient,
    fake_provider: FakeProvider,
    fake_limiter: FakeRateLimiter,
) -> None:
    attach_cache(client)

    first = client.post("/v1/chat/completions", json=REQUEST_BODY)
    second = client.post("/v1/chat/completions", json=REQUEST_BODY)

    assert first.status_code == second.status_code == 200
    assert first.headers["X-LLM-Gateway-Cache"] == "MISS"
    assert second.headers["X-LLM-Gateway-Cache"] == "HIT"
    assert first.json() == second.json()
    assert fake_provider.complete_calls == 1
    assert len(fake_limiter.consumed) == 2
    assert fake_limiter.consumed[1]["estimated_tokens"] == 0

    report = client.get(
        f"/admin/v1/teams/{client.team_id}/usage",
        headers={"X-Admin-Token": "admin-test-token"},
    )
    assert report.status_code == 200
    cached_rows = [row for row in report.json()["records"] if row["cache_hit"]]
    assert len(cached_rows) == 1
    assert cached_rows[0]["status"] == "succeeded"
    assert float(cached_rows[0]["actual_cost_usd"]) == 0
    assert cached_rows[0]["prompt_tokens"] == 10
    assert cached_rows[0]["completion_tokens"] == 8

    metrics, _ = client.app.state.gateway_metrics.render()
    assert b'llm_gateway_response_cache_events_total{result="hit"} 1.0' in metrics


def test_request_payload_changes_do_not_reuse_cached_response(
    client: TestClient,
    fake_provider: FakeProvider,
) -> None:
    attach_cache(client)
    first = client.post("/v1/chat/completions", json=REQUEST_BODY)
    changed = client.post(
        "/v1/chat/completions",
        json={**REQUEST_BODY, "max_tokens": 33},
    )

    assert first.status_code == changed.status_code == 200
    assert changed.headers["X-LLM-Gateway-Cache"] == "MISS"
    assert fake_provider.complete_calls == 2


def test_cache_control_no_store_bypasses_read_and_write(
    client: TestClient,
    fake_provider: FakeProvider,
) -> None:
    attach_cache(client)
    first = client.post("/v1/chat/completions", json=REQUEST_BODY)
    bypassed = client.post(
        "/v1/chat/completions",
        json=REQUEST_BODY,
        headers={"Cache-Control": "no-store"},
    )
    third = client.post("/v1/chat/completions", json=REQUEST_BODY)

    assert first.headers["X-LLM-Gateway-Cache"] == "MISS"
    assert bypassed.headers["X-LLM-Gateway-Cache"] == "BYPASS"
    assert third.headers["X-LLM-Gateway-Cache"] == "HIT"
    assert fake_provider.complete_calls == 2


def test_tool_requests_are_never_cached(
    client: TestClient,
    fake_provider: FakeProvider,
) -> None:
    attach_cache(client)
    tool_body = {
        "messages": [{"role": "user", "content": "Do not execute this tool."}],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "lookup",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ],
        "tool_choice": "none",
    }
    first = client.post("/v1/chat/completions", json=tool_body)
    second = client.post("/v1/chat/completions", json=tool_body)

    assert first.status_code == second.status_code == 200
    assert first.headers["X-LLM-Gateway-Cache"] == "BYPASS"
    assert fake_provider.complete_calls == 2


def test_cache_read_outage_falls_back_to_provider(
    client: TestClient,
    fake_provider: FakeProvider,
) -> None:
    cache = attach_cache(client)
    cache.fail_get = True

    result = client.post("/v1/chat/completions", json=REQUEST_BODY)

    assert result.status_code == 200
    assert result.headers["X-LLM-Gateway-Cache"] == "UNAVAILABLE"
    assert fake_provider.complete_calls == 1


def test_redis_cache_round_trip_uses_team_key_and_configured_ttl() -> None:
    async def scenario() -> None:
        redis = MemoryRedis()
        cache = RedisResponseCache(redis, key_prefix="test", ttl_seconds=120)
        provider = FakeProvider()
        request = ChatCompletionRequest(messages=[{"role": "user", "content": "Hello"}])
        response = await provider.complete(request)

        stored = await cache.set(
            team_id="team-a",
            fingerprint="fingerprint",
            provider="openai",
            response=response,
        )
        loaded = await cache.get(team_id="team-a", fingerprint="fingerprint")
        other_team = await cache.get(team_id="team-b", fingerprint="fingerprint")

        assert stored is True
        assert loaded is not None
        assert loaded.provider == "openai"
        assert loaded.response.model_dump(mode="json") == response.model_dump(mode="json")
        assert other_team is None
        assert list(redis.expiries.values()) == [120]

    asyncio.run(scenario())


def test_cache_write_outage_does_not_fail_successful_inference(
    client: TestClient,
    fake_provider: FakeProvider,
) -> None:
    cache = attach_cache(client)
    cache.fail_set = True

    result = client.post("/v1/chat/completions", json=REQUEST_BODY)

    assert result.status_code == 200
    assert result.headers["X-LLM-Gateway-Cache"] == "UNAVAILABLE"
    assert fake_provider.complete_calls == 1


def test_oversized_response_is_not_stored() -> None:
    async def scenario() -> None:
        redis = MemoryRedis()
        cache = RedisResponseCache(redis, max_entry_bytes=1)
        provider = FakeProvider()
        request = ChatCompletionRequest(messages=[{"role": "user", "content": "Hello"}])
        response = await provider.complete(request)

        stored = await cache.set(
            team_id="team-a",
            fingerprint="large-entry",
            provider="openai",
            response=response,
        )

        assert stored is False
        assert not redis.values

    asyncio.run(scenario())
