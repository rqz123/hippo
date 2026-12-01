"""Web admin API (JWT): bootstrap, users, invites, Earshot devices."""

import pytest
from fastapi.testclient import TestClient

from conftest import make_member

from app.main import app
from app.repositories import account_repository as repo


@pytest.fixture
def client():
    with TestClient(app) as c:
        token = c.post("/api/auth/login", data={"username": "admin", "password": "pw"}).json()["access_token"]
        c.headers["Authorization"] = f"Bearer {token}"
        yield c


def test_requires_login():
    with TestClient(app) as c:
        assert c.get("/api/hippo/users").status_code == 401


def test_bootstrap_creates_family_and_admin_invite(client, session, tg):
    r = client.post("/api/hippo/bootstrap", json={"family_name": "Zhang", "admin_name": "Richard"})
    assert r.status_code == 200
    body = r.json()
    assert body["role"] == "admin"
    assert body["link"].startswith("https://t.me/hippo_test_bot?start=HIPPO-")

    # Re-running before anyone joined replaces the admin link instead of erroring
    r2 = client.post("/api/hippo/bootstrap", json={"family_name": "Zhang", "admin_name": "Richard"})
    assert r2.status_code == 200
    assert repo.get_invite_token(session, body["token_id"]).status == "expired"
    assert len(repo.list_families(session)) == 1

    make_member(session, role="admin")
    r3 = client.post("/api/hippo/bootstrap", json={"family_name": "X", "admin_name": "Y"})
    assert r3.status_code == 409


def test_overview_lists_users_with_bindings(client, session):
    user, _ = make_member(session)
    data = client.get("/api/hippo/overview").json()
    assert data["initialized"] is True
    u = data["users"][0]
    assert u["id"] == user.id
    assert u["bindings"][0]["channel"] == "telegram"


def test_cannot_delete_last_admin(client, session):
    admin, _ = make_member(session, role="admin")
    assert client.delete(f"/api/hippo/users/{admin.id}").status_code == 403


def test_pair_earshot_device_returns_env_once(client, session):
    user, _ = make_member(session)
    r = client.post("/api/hippo/earshot/devices", json={"device_id": "kitchen", "user_id": user.id})
    assert r.status_code == 201
    body = r.json()
    assert "HIPPO_DEVICE_KEY=" + body["api_key"] in body["env"]
    assert body["online"] is False
    listed = client.get("/api/hippo/earshot/devices").json()
    assert listed[0]["device_id"] == "kitchen" and "api_key" not in listed[0]
    assert client.patch("/api/hippo/earshot/devices/kitchen", json={"speak_pushes": False}).json()["speak_pushes"] is False
    assert client.delete("/api/hippo/earshot/devices/kitchen").status_code == 204
    assert repo.get_binding(session, "earshot", "kitchen") is None


def test_invites_crud(client, session, tg):
    _, family = make_member(session, role="admin")
    r = client.post("/api/hippo/invites", json={"family_id": family.id, "invitee_name": "Mom"})
    assert r.status_code == 201
    tok = r.json()["token_id"]
    assert client.delete(f"/api/hippo/invites/{tok}").status_code == 204
    assert repo.get_invite_token(session, tok).status == "expired"
