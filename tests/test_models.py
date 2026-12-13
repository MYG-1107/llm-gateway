"""Authenticated model listing tests."""

from fastapi.testclient import TestClient


def test_models_lists_configured_default_model(client: TestClient) -> None:
    response = client.get("/v1/models")

    assert response.status_code == 200
    assert response.json()["object"] == "list"
    assert response.json()["data"][0]["id"] == "test-model"


def test_models_endpoint_requires_team_api_key(client: TestClient) -> None:
    client.headers.pop("Authorization", None)
    response = client.get("/v1/models")

    assert response.status_code == 401
