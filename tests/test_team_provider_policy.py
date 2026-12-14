"""Tests for tenant-specific provider and model governance."""

from fastapi.testclient import TestClient

from app.services.chat import ProviderRoute


def _set_policy(client: TestClient, **payload) -> dict:
    response = client.patch(
        f"/admin/v1/teams/{client.team_id}/provider-policy",
        headers={"X-Admin-Token": "admin-test-token"},
        json=payload,
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_admin_can_read_update_and_clear_team_provider_policy(client: TestClient) -> None:
    updated = _set_policy(
        client,
        allowed_providers=["openai"],
        allowed_models=["test-model"],
    )
    assert updated["allowed_providers"] == ["openai"]
    assert updated["allowed_models"] == ["test-model"]

    read = client.get(
        f"/admin/v1/teams/{client.team_id}/provider-policy",
        headers={"X-Admin-Token": "admin-test-token"},
    )
    assert read.status_code == 200
    assert read.json()["allowed_providers"] == ["openai"]

    cleared = _set_policy(client, allowed_providers=None, allowed_models=None)
    assert cleared["allowed_providers"] is None
    assert cleared["allowed_models"] is None


def test_explicit_disallowed_provider_is_rejected_before_inference(
    client: TestClient,
    fake_provider,
) -> None:
    _set_policy(client, allowed_providers=["anthropic"])
    response = client.post(
        "/v1/chat/completions",
        json={
            "provider": "openai",
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert response.status_code == 403
    assert response.json()["detail"]["error"] == "team_provider_policy_violation"
    assert fake_provider.complete_calls == 0


def test_disallowed_default_model_is_rejected_before_inference(
    client: TestClient,
    fake_provider,
) -> None:
    _set_policy(client, allowed_models=["different-model"])
    response = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 403
    assert response.json()["detail"]["error"] == "team_provider_policy_violation"
    assert fake_provider.complete_calls == 0


def test_disallowed_fallback_candidate_is_filtered_before_execution(
    client: TestClient,
    fake_provider,
    monkeypatch,
) -> None:
    _set_policy(client, allowed_providers=["openai"])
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


def test_empty_provider_allowlist_denies_all_routes(client: TestClient, fake_provider) -> None:
    _set_policy(client, allowed_providers=[])
    response = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 403
    assert fake_provider.complete_calls == 0


def test_policy_is_rechecked_before_idempotent_response_replay(
    client: TestClient,
    fake_provider,
) -> None:
    payload = {"messages": [{"role": "user", "content": "hello"}]}
    headers = {"Idempotency-Key": "policy-replay-protection"}
    first = client.post("/v1/chat/completions", json=payload, headers=headers)
    assert first.status_code == 200
    assert fake_provider.complete_calls == 1

    _set_policy(client, allowed_providers=["anthropic"])
    replay = client.post("/v1/chat/completions", json=payload, headers=headers)
    assert replay.status_code == 403
    assert replay.json()["error"]["code"] == "team_provider_policy_violation"
    assert fake_provider.complete_calls == 1


def test_unknown_provider_is_rejected_by_admin_policy_validation(client: TestClient) -> None:
    response = client.patch(
        f"/admin/v1/teams/{client.team_id}/provider-policy",
        headers={"X-Admin-Token": "admin-test-token"},
        json={"allowed_providers": ["made-up-provider"]},
    )
    assert response.status_code == 422
