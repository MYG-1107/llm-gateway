"""Enterprise API-key permissions, quota enforcement, lifecycle, and audit tests."""

import pytest
from fastapi.testclient import TestClient

from app.tenancy.security import hash_api_key
from tests.structured_output_support import STRUCTURED_RESPONSE_FORMAT

ADMIN = {"X-Admin-Token": "admin-test-token"}


def create_key(client: TestClient, **values) -> dict:
    response = client.post(
        f"/admin/v1/teams/{client.team_id}/api-keys",
        headers=ADMIN,
        json={"name": "service-key", **values},
    )
    assert response.status_code == 201, response.text
    return response.json()


def authenticate(client: TestClient, key: dict) -> None:
    client.headers["Authorization"] = f"Bearer {key['api_key']}"


def test_key_scopes_and_quotas_are_configurable(client: TestClient) -> None:
    key = create_key(
        client,
        scopes=["chat:completions"],
        requests_per_minute_limit=4,
        tokens_per_minute_limit=4000,
    )
    assert key["scopes"] == ["chat:completions"]
    rows = client.get(
        f"/admin/v1/teams/{client.team_id}/api-keys",
        headers=ADMIN,
    ).json()
    item = next(row for row in rows if row["id"] == key["id"])
    assert item["requests_per_minute_limit"] == 4
    assert item["tokens_per_minute_limit"] == 4000
    assert "api_key" not in item
    assert "key_hash" not in item


@pytest.mark.parametrize(
    "quota",
    [
        {"requests_per_minute_limit": 13},
        {"tokens_per_minute_limit": 12001},
    ],
)
def test_key_quotas_cannot_exceed_team_limits(
    client: TestClient,
    quota: dict,
) -> None:
    response = client.post(
        f"/admin/v1/teams/{client.team_id}/api-keys",
        headers=ADMIN,
        json={"name": "too-high", **quota},
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    "quota",
    [
        {"requests_per_minute_limit": 13},
        {"tokens_per_minute_limit": 12001},
    ],
)
def test_policy_updates_cannot_exceed_team_limits(
    client: TestClient,
    quota: dict,
) -> None:
    key = create_key(client)
    response = client.patch(
        f"/admin/v1/api-keys/{key['id']}/policy",
        headers=ADMIN,
        json=quota,
    )
    assert response.status_code == 422


def test_missing_completion_scope_is_rejected(client: TestClient) -> None:
    key = create_key(client, scopes=["chat:stream"])
    authenticate(client, key)

    response = client.post(
        "/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "hello"}], "max_tokens": 8},
    )

    assert response.status_code == 403
    assert response.json()["detail"]["error"] == "api_key_scope_missing"


def test_streaming_requires_stream_scope(client: TestClient) -> None:
    key = create_key(client, scopes=["chat:completions"])
    authenticate(client, key)

    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "hello"}],
            "max_tokens": 8,
            "stream": True,
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"]["missing_scopes"] == ["chat:stream"]


def test_tool_calling_requires_tool_scope(client: TestClient) -> None:
    key = create_key(client, scopes=["chat:completions"])
    authenticate(client, key)

    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "Check the weather."}],
            "max_tokens": 8,
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "get_weather",
                        "parameters": {
                            "type": "object",
                            "properties": {"city": {"type": "string"}},
                            "required": ["city"],
                            "additionalProperties": False,
                        },
                        "strict": True,
                    },
                }
            ],
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"]["missing_scopes"] == ["chat:tools"]


def test_structured_outputs_require_structured_output_scope(
    client: TestClient,
) -> None:
    key = create_key(client, scopes=["chat:completions"])
    authenticate(client, key)

    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "Return a person record."}],
            "max_tokens": 8,
            "response_format": STRUCTURED_RESPONSE_FORMAT,
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"]["missing_scopes"] == [
        "chat:structured_outputs"
    ]


def test_chat_passes_key_quotas_to_limiter_and_refunds(
    client: TestClient,
) -> None:
    key = create_key(
        client,
        scopes=["chat:completions"],
        requests_per_minute_limit=4,
        tokens_per_minute_limit=4000,
    )
    authenticate(client, key)

    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "hello"}],
            "max_tokens": 128,
        },
    )

    assert response.status_code == 200, response.text
    limiter = client.app.state.rate_limiter
    consumed = limiter.consumed[-1]
    assert consumed["api_key_id"] == key["id"]
    assert consumed["api_key_requests_per_minute"] == 4
    assert consumed["api_key_tokens_per_minute"] == 4000

    # The mocked provider uses fewer tokens than the admission reservation.
    assert limiter.refunds
    refund = limiter.refunds[-1]
    assert refund["api_key_id"] == key["id"]
    assert refund["api_key_tokens_per_minute"] == 4000
    assert refund["tokens"] > 0


def test_rotation_revokes_old_key_and_preserves_policy(client: TestClient) -> None:
    old = create_key(
        client,
        scopes=["chat:completions"],
        requests_per_minute_limit=3,
        tokens_per_minute_limit=3000,
    )
    rotated = client.post(
        f"/admin/v1/api-keys/{old['id']}/rotate",
        headers=ADMIN,
    )
    assert rotated.status_code == 201, rotated.text
    new = rotated.json()
    assert new["scopes"] == ["chat:completions"]
    assert new["requests_per_minute_limit"] == 3
    assert new["tokens_per_minute_limit"] == 3000

    authenticate(client, old)
    assert client.get("/v1/models").status_code == 401
    authenticate(client, new)
    assert client.get("/v1/models").status_code == 200

    audit = client.get(
        f"/admin/v1/teams/{client.team_id}/api-key-audit-events",
        headers=ADMIN,
    )
    actions = {event["action"] for event in audit.json()}
    assert {"created", "rotated", "created_by_rotation"} <= actions
    assert old["api_key"] not in audit.text
    assert new["api_key"] not in audit.text
    assert hash_api_key(old["api_key"]) not in audit.text
    assert hash_api_key(new["api_key"]) not in audit.text


def test_key_policy_updates_are_audited(client: TestClient) -> None:
    key = create_key(client)
    response = client.patch(
        f"/admin/v1/api-keys/{key['id']}/policy",
        headers=ADMIN,
        json={"scopes": ["chat:completions"], "tokens_per_minute_limit": 500},
    )
    assert response.status_code == 200
    assert response.json()["tokens_per_minute_limit"] == 500

    audit = client.get(
        f"/admin/v1/teams/{client.team_id}/api-key-audit-events",
        headers=ADMIN,
    )
    assert any(event["action"] == "policy_updated" for event in audit.json())


def test_policy_update_rejects_expiry_in_the_past(client: TestClient) -> None:
    key = create_key(client)
    response = client.patch(
        f"/admin/v1/api-keys/{key['id']}/policy",
        headers=ADMIN,
        json={"expires_at": "2020-01-01T00:00:00Z"},
    )
    assert response.status_code == 422


def test_existing_style_keys_keep_full_access(client: TestClient) -> None:
    rows = client.get(
        f"/admin/v1/teams/{client.team_id}/api-keys",
        headers=ADMIN,
    ).json()
    existing = next(row for row in rows if row["id"] == client.api_key_id)
    assert set(existing["scopes"]) == {
        "chat:completions",
        "chat:stream",
        "chat:tools",
        "chat:structured_outputs",
    }
