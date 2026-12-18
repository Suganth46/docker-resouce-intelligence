import json
from unittest.mock import Mock

from fastapi.testclient import TestClient

from dri.api.access import fingerprint, password_hash
from dri.api.server import DRIAPIServer
from dri.config import DRIConfig


def test_team_permissions_login_and_tokens(monkeypatch, tmp_path):
    path = tmp_path / "users.json"
    accounts = {role: {"role": role, "token_sha256": fingerprint(role + "-token")}
                for role in ("viewer", "operator", "admin")}
    accounts["viewer"]["hash"] = password_hash("private-passphrase")
    path.write_text(json.dumps(accounts))
    assert "private-passphrase" not in path.read_text()
    monkeypatch.setenv("DRI_USERS_FILE", str(path))
    server = DRIAPIServer(DRIConfig(), Mock(), Mock(), Mock())
    client = TestClient(server.app, base_url="https://test")
    assert client.get("/api/v1/metrics").status_code == 401
    assert client.get("/metrics").status_code == 401
    assert client.get("/api/v1/metrics", headers={"X-Api-Key": "test"}).status_code == 401
    login = {"user": "viewer", "password": "private-passphrase"}
    assert client.post("/api/v1/login", json=login).status_code == 200
    assert client.get("/api/v1/session").json()["role"] == "viewer"
    key = next(iter(server.app.state.access.sessions))
    server.app.state.access.sessions[key] = ("viewer", 0)
    assert client.get("/api/v1/metrics").status_code == 401
    assert client.get("/metrics").status_code == 401
    client.post("/api/v1/login", json=login)
    client.post("/api/v1/logout")
    assert not server.app.state.access.sessions
    for role in accounts:
        headers = {"Authorization": "Bearer " + role + "-token"}
        for endpoint in ("actions/id/approve", "actions/id/reject", "actions/id/rollback",
                         "containers/id/explain/ai"):
            result = client.post("/api/v1/" + endpoint, headers=headers)
            assert result.status_code == 403 if role == "viewer" else result.status_code not in (401, 403)
    for _ in range(5):
        assert client.post("/api/v1/login", json=dict(login, password="wrong")).status_code == 401
    assert client.post("/api/v1/login", json=login).status_code == 429
