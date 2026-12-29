"""Regression tests for global model policies and tenant usage governance."""

from fastapi.testclient import TestClient

from app.services.chat import ProviderRoute


def _update_team_policy(client: TestClient, **payload) -> dict:
    response = client.patch(
        f"/admin/v1/teams/{client.team_id}/usage-policy",
        headers={"X-Admin-Token": "admin-test-token"},
        json=payload,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _upsert_model_policy(client: TestClient, **payload) -> dict:
    response = client.put(
        "/admin/v1/model-policies",
        headers={"X-Admin-Token": "admin-test-token"},
        json=payload,
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_model_policy_can_be_created_updated_and_listed(client: TestClient) -> None:
    policy = _upsert_model_policy(
        client,
        provider="openai",
        model="test-model",
        max_context_tokens=4096,
        max_prompt_tokens=3000,
        max_completion_tokens=1024,
        supports_streaming=False,
        supports_tool_calling=True,
        supports_structured_outputs=False,
    )
    assert policy["max_context_tokens"] == 4096
    assert policy["supports_streaming"] is False
    assert policy["supports_structured_outputs"] is False

    listed = client.get(
        "/admin/v1/model-policies",
        headers={"X-Admin-Token": "admin-test-token"},
    )
    assert listed.status_code == 200
    assert any(item["model"] == "test-model" for item in listed.json())

    fetched = client.get(
        "/admin/v1/model-policies/openai/test-model",
        headers={"X-Admin-Token": "admin-test-token"},
    )
    assert fetched.status_code == 200
    assert fetched.json()["id"] == policy["id"]

    updated = _upsert_model_policy(
        client,
        provider="openai",
        model="test-model",
        is_enabled=False,
    )
    assert updated["id"] == policy["id"]
    assert updated["is_enabled"] is False


def test_team_completion_limit_rejects_before_provider_call(
    client: TestClient,
    fake_provider,
) -> None:
    _update_team_policy(client, max_completion_tokens=8)
    response = client.post(
        "/v1/chat/completions",
        json={
            "max_tokens": 16,
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"]["error"] == "team_request_limit_exceeded"
    assert fake_provider.complete_calls == 0


def test_team_prompt_limit_rejects_before_provider_call(
    client: TestClient,
    fake_provider,
) -> None:
    _update_team_policy(client, max_prompt_tokens=1)
    response = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "a longer message"}]},
    )
    assert response.status_code == 422
    assert response.json()["detail"]["error"] == "team_request_limit_exceeded"
    assert fake_provider.complete_calls == 0


def test_team_context_limit_includes_prompt_and_completion(
    client: TestClient,
    fake_provider,
) -> None:
    _update_team_policy(client, max_context_tokens=1024)
    response = client.post(
        "/v1/chat/completions",
        json={
            "max_tokens": 1024,
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"]["error"] == "team_request_limit_exceeded"
    assert fake_provider.complete_calls == 0


def test_team_can_disable_streaming(client: TestClient, fake_provider) -> None:
    _update_team_policy(client, allow_streaming=False)
    response = client.post(
        "/v1/chat/completions",
        json={
            "stream": True,
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert response.status_code == 403
    assert response.json()["detail"]["feature"] == "streaming"
    assert fake_provider.complete_calls == 0


def test_team_can_disable_tool_calling(client: TestClient, fake_provider) -> None:
    _update_team_policy(client, allow_tool_calling=False)
    response = client.post(
        "/v1/chat/completions",
        json={
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "lookup",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ],
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert response.status_code == 403
    assert response.json()["detail"]["feature"] == "tool_calling"
    assert fake_provider.complete_calls == 0


def test_team_can_disable_structured_outputs(client: TestClient, fake_provider) -> None:
    _update_team_policy(client, allow_structured_outputs=False)
    response = client.post(
        "/v1/chat/completions",
        json={
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "result",
                    "schema": {
                        "type": "object",
                        "properties": {},
                        "required": [],
                        "additionalProperties": False,
                    },
                },
            },
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert response.status_code == 403
    assert response.json()["detail"]["feature"] == "structured_outputs"
    assert fake_provider.complete_calls == 0


def test_disabled_model_is_rejected_before_provider_call(
    client: TestClient,
    fake_provider,
) -> None:
    _upsert_model_policy(
        client,
        provider="openai",
        model="test-model",
        is_enabled=False,
    )
    response = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 403
    assert response.json()["detail"]["error"] == "model_disabled"
    assert fake_provider.complete_calls == 0


def test_model_completion_limit_is_enforced(
    client: TestClient,
    fake_provider,
) -> None:
    _upsert_model_policy(
        client,
        provider="openai",
        model="test-model",
        max_completion_tokens=8,
    )
    response = client.post(
        "/v1/chat/completions",
        json={
            "max_tokens": 16,
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"]["error"] == "model_request_limit_exceeded"
    assert fake_provider.complete_calls == 0


def test_model_feature_capability_filters_incompatible_route(
    client: TestClient,
    fake_provider,
) -> None:
    _upsert_model_policy(
        client,
        provider="openai",
        model="test-model",
        supports_streaming=False,
    )
    response = client.post(
        "/v1/chat/completions",
        json={
            "stream": True,
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert response.status_code == 403
    assert response.json()["detail"]["error"] == "model_feature_not_supported"
    assert fake_provider.complete_calls == 0


def test_model_policy_filters_disallowed_fallback_before_routing(
    client: TestClient,
    fake_provider,
    monkeypatch,
) -> None:
    _upsert_model_policy(
        client,
        provider="anthropic",
        model="claude-test",
        is_enabled=False,
    )
    service = client.app.state.chat_service
    monkeypatch.setattr(
        service,
        "resolve_routes",
        lambda _payload: [
            ProviderRoute(provider="openai", model="test-model"),
            ProviderRoute(provider="anthropic", model="claude-test"),
        ],
    )
    response = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 200, response.text
    assert fake_provider.complete_calls == 1


def test_idempotent_replay_respects_a_new_model_disable_policy(
    client: TestClient,
    fake_provider,
) -> None:
    payload = {"messages": [{"role": "user", "content": "hello"}]}
    headers = {"Idempotency-Key": "model-policy-replay-protection"}
    first = client.post("/v1/chat/completions", json=payload, headers=headers)
    assert first.status_code == 200
    assert fake_provider.complete_calls == 1

    _upsert_model_policy(
        client,
        provider="openai",
        model="test-model",
        is_enabled=False,
    )
    replay = client.post("/v1/chat/completions", json=payload, headers=headers)
    assert replay.status_code == 403
    assert replay.json()["error"]["code"] == "model_policy_violation"
    assert fake_provider.complete_calls == 1
