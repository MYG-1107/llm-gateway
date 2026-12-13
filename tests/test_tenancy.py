"""Team provisioning and API-key lifecycle tests."""

from fastapi.testclient import TestClient

from app.tenancy.security import hash_api_key


def test_admin_endpoint_requires_admin_token(client: TestClient) -> None:
    response = client.post(
        "/admin/v1/teams",
        json={"name": "blocked-team"},
    )

    assert response.status_code == 401


def test_team_api_key_is_returned_with_one_time_secret(client: TestClient) -> None:
    response = client.post(
        f"/admin/v1/teams/{client.team_id}/api-keys",
        headers={"X-Admin-Token": "admin-test-token"},
        json={"name": "secondary-key"},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["api_key"].startswith("lgw_")
    assert body["key_prefix"] == body["api_key"][:12]
    assert body["warning"] == "Store this key securely. It will not be shown again."
    assert hash_api_key(body["api_key"]) != body["api_key"]


def test_team_creation_rejects_duplicate_names(client: TestClient) -> None:
    response = client.post(
        "/admin/v1/teams",
        headers={"X-Admin-Token": "admin-test-token"},
        json={"name": "test-team"},
    )

    assert response.status_code == 409


def test_revoked_key_cannot_authenticate(client: TestClient) -> None:
    response = client.delete(
        f"/admin/v1/api-keys/{client.api_key_id}",
        headers={"X-Admin-Token": "admin-test-token"},
    )
    assert response.status_code == 200
    assert response.json() == {"id": client.api_key_id, "is_active": False}

    client.headers.pop("Authorization", None)
    client.headers.update({"Authorization": f"Bearer {client.api_key_value}"})
    protected_response = client.get("/v1/models")

    assert protected_response.status_code == 401


def test_api_key_expiry_must_be_in_the_future(client: TestClient) -> None:
    response = client.post(
        f"/admin/v1/teams/{client.team_id}/api-keys",
        headers={"X-Admin-Token": "admin-test-token"},
        json={
            "name": "expired-key",
            "expires_at": "2020-01-01T00:00:00Z",
        },
    )

    assert response.status_code == 422
