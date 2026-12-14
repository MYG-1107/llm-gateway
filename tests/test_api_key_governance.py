"""Enterprise API-key permission scopes, quotas, rotation, and audit tests."""
from fastapi.testclient import TestClient

ADMIN={"X-Admin-Token":"admin-test-token"}


def create_key(client:TestClient,**values)->dict:
    response=client.post(f"/admin/v1/teams/{client.team_id}/api-keys",
                         headers=ADMIN,json={"name":"service-key",**values})
    assert response.status_code==201,response.text
    return response.json()


def test_key_scopes_and_quotas_are_configurable(client:TestClient)->None:
    key=create_key(client,scopes=["chat:completions"],requests_per_minute_limit=4,tokens_per_minute_limit=4000)  # noqa: E501
    assert key["scopes"]==["chat:completions"]
    rows=client.get(f"/admin/v1/teams/{client.team_id}/api-keys",headers=ADMIN).json()
    item=next(x for x in rows if x["id"]==key["id"])
    assert item["requests_per_minute_limit"]==4
    assert "api_key" not in item and "key_hash" not in item


def test_key_quota_cannot_exceed_team_limit(client:TestClient)->None:
    r=client.post(f"/admin/v1/teams/{client.team_id}/api-keys",headers=ADMIN,
                  json={"name":"too-high","requests_per_minute_limit":13})
    assert r.status_code==422


def test_missing_completion_scope_is_rejected(client:TestClient)->None:
    key=create_key(client,scopes=["chat:stream"])
    client.headers["Authorization"]=f"Bearer {key['api_key']}"
    r=client.post("/v1/chat/completions",json={"messages":[{"role":"user","content":"hello"}],"max_tokens":8})  # noqa: E501
    assert r.status_code==403 and r.json()["detail"]["error"]=="api_key_scope_missing"


def test_streaming_requires_stream_scope(client:TestClient)->None:
    key=create_key(client,scopes=["chat:completions"])
    client.headers["Authorization"]=f"Bearer {key['api_key']}"
    r=client.post("/v1/chat/completions",json={"messages":[{"role":"user","content":"hello"}],"max_tokens":8,"stream":True})  # noqa: E501
    assert r.status_code==403 and r.json()["detail"]["missing_scopes"]==["chat:stream"]


def test_rotation_revokes_old_key_and_preserves_policy(client:TestClient)->None:
    old=create_key(client,scopes=["chat:completions"],requests_per_minute_limit=3)
    rotated=client.post(f"/admin/v1/api-keys/{old['id']}/rotate",headers=ADMIN)
    assert rotated.status_code==201,rotated.text
    new=rotated.json()
    assert new["scopes"]==["chat:completions"] and new["requests_per_minute_limit"]==3
    client.headers["Authorization"]=f"Bearer {old['api_key']}"
    assert client.get("/v1/models").status_code==401
    client.headers["Authorization"]=f"Bearer {new['api_key']}"
    assert client.get("/v1/models").status_code==200
    audit=client.get(f"/admin/v1/teams/{client.team_id}/api-key-audit-events",headers=ADMIN)
    actions={x["action"] for x in audit.json()}
    assert {"created","rotated","created_by_rotation"}<=actions
    assert old["api_key"] not in audit.text and new["api_key"] not in audit.text


def test_key_policy_updates_are_audited(client:TestClient)->None:
    key=create_key(client)
    r=client.patch(f"/admin/v1/api-keys/{key['id']}/policy",headers=ADMIN,
                   json={"scopes":["chat:completions"],"tokens_per_minute_limit":500})
    assert r.status_code==200 and r.json()["tokens_per_minute_limit"]==500
    audit=client.get(f"/admin/v1/teams/{client.team_id}/api-key-audit-events",headers=ADMIN)
    assert any(x["action"]=="policy_updated" for x in audit.json())


def test_existing_style_keys_keep_full_access(client:TestClient)->None:
    rows=client.get(f"/admin/v1/teams/{client.team_id}/api-keys",headers=ADMIN).json()
    existing=next(x for x in rows if x["id"]==client.api_key_id)
    assert set(existing["scopes"])=={"chat:completions","chat:stream","chat:tools","chat:structured_outputs"}  # noqa: E501
