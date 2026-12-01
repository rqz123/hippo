"""Earshot ask / push socket, internal push fan-out, observer-mode traffic."""

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from conftest import make_member, tg_message

from app.channels.earshot import EarshotChannel, match_spoken_action, speakable
from app.main import app
from app.models.chat import Message
from app.repositories import account_repository as repo
from app.services import delivery_service

INTERNAL = {"X-Hippo-API-Key": "internal-key"}


@pytest.fixture
def client():
    delivery_service.register_channel(EarshotChannel())
    with TestClient(app) as c:
        yield c


@pytest.fixture
def device(session):
    user, family = make_member(session)
    dev, key = repo.pair_device(session, "earshot-test", user.id, label="Living room")
    return user, family, key


def _ask(client, key, text, **kw):
    return client.post("/api/channels/earshot/ask", headers={"X-Earshot-Key": key},
                       json={"device_id": "earshot-test", "text": text, **kw})


def test_ask_requires_device_key(client, device):
    assert _ask(client, "wrong", "hi").status_code == 401


def test_ask_routes_through_dispatch_as_voice(client, device, services):
    user, family, key = device
    with patch("app.services.dispatch_service.detect_intent",
               return_value={"intent": "list_reminders", "entities": {}}):
        r = _ask(client, key, "我这周有什么提醒")
    assert r.status_code == 200
    assert r.json()["reply"] == "OK list_reminders" and r.json()["by"] == "intent"
    assert services[-1]["source"] == "voice" and services[-1]["user_id"] == user.id


def test_ask_chat_fallback_uses_voice_style(client, device, services):
    _, _, key = device
    with patch("app.services.dispatch_service.detect_intent", return_value=None), \
         patch("app.services.chat_service.llm_chat_reply", return_value="**你好**！😀 我在。") as chat:
        r = _ask(client, key, "你好呀")
    assert chat.call_args.kwargs["voice"] is True
    assert r.json()["by"] == "chat"
    assert r.json()["speak"] == "你好！ 我在。"
    assert r.json()["reply"] == "**你好**！😀 我在。"


def test_push_reaches_telegram_and_earshot_then_spoken_ack(client, device, tg, services, session):
    user, _, key = device
    with client.websocket_connect("/api/channels/earshot/ws?device_id=earshot-test",
                                  headers={"X-Earshot-Key": key}) as ws:
        assert ws.receive_json()["type"] == "hello"
        _report_state(ws, accepting_pushes=True)  # a Conversation session with Connect to Hippo runs
        r = client.post("/api/internal/push", headers=INTERNAL, json={
            "user_id": user.id, "message": "交水费", "source_service": "brain", "kind": "reminder",
            "actions": [
                {"label": "✅ 完成", "intent": "acknowledge_reminder", "entities": {"short_id": 7}},
                {"label": "⏰ 10分钟后", "intent": "snooze_thread", "entities": {"short_id": 7, "delay_minutes": 10}},
            ],
        })
        assert r.status_code == 204
        frame = ws.receive_json()
        assert frame["type"] == "say" and frame["text"] == "交水费" and frame["kind"] == "reminder"
        assert tg.fake.sent()[-1]["text"] == "交水费"  # Telegram got it too

        r = _ask(client, key, "知道了", reply_to=frame["id"])
        assert services[-1]["intent"] == "acknowledge_reminder"
        assert services[-1]["entities"] == {"short_id": 7}
        assert r.json()["by"] == "action"

        ws.send_json({"type": "status", "id": frame["id"], "status": "spoken"})
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"
    session.expire_all()
    assert session.get(Message, frame["id"]).delivery_status == "spoken"


def _report_state(ws, **state):
    ws.send_json({"type": "state", "hippo": True, "mode": "conversation", "state": "running",
                  "answer_ai": "local", "answer_ai_at": 0, **state})
    ws.send_json({"type": "ping"})  # frames are handled in order: the pong means the state is in
    while (f := ws.receive_json())["type"] != "pong":
        pass


def test_push_without_conversation_session_goes_to_telegram_only(client, device, tg):
    user, _, key = device
    with client.websocket_connect("/api/channels/earshot/ws?device_id=earshot-test",
                                  headers={"X-Earshot-Key": key}) as ws:
        assert ws.receive_json()["type"] == "hello"
        _report_state(ws, accepting_pushes=False, mode="captions")
        r = client.post("/api/internal/push", headers=INTERNAL,
                        json={"user_id": user.id, "message": "开会", "source_service": "brain", "kind": "reminder"})
        assert r.status_code == 204
        assert tg.fake.sent()[-1]["text"] == "开会"
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"  # no say frame came before it


def test_ai_setting_syncs_both_ways(client, device, session):
    from app.services import ai_settings
    _, _, key = device
    with client.websocket_connect("/api/channels/earshot/ws?device_id=earshot-test",
                                  headers={"X-Earshot-Key": key}) as ws:
        assert ws.receive_json()["type"] == "hello"
        # The device switched to cloud later than Hippo's last change: Hippo follows
        _report_state(ws, answer_ai="cloud", answer_ai_at=1000.0)
        session.expire_all()
        assert ai_settings.get(session, "chat") == ("cloud", 1000.0)
        # Changed in Hippo's admin: sent to the device
        token = client.post("/api/auth/login", data={"username": "admin", "password": "pw"}).json()["access_token"]
        r = client.put("/api/hippo/ai-settings", json={"feature": "chat", "mode": "local"},
                       headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        frame = ws.receive_json()
        assert frame["type"] == "settings" and frame["answer_ai"] == "local" and frame["at"] > 1000
        # A device reporting an older value gets Hippo's back
        ws.send_json({"type": "state", "answer_ai": "cloud", "answer_ai_at": 500.0})
        frame = ws.receive_json()
        assert frame["type"] == "settings" and frame["answer_ai"] == "local"


def test_push_with_offline_earshot_still_reaches_telegram(client, device, tg):
    user, _, _ = device
    r = client.post("/api/internal/push", headers=INTERNAL,
                    json={"user_id": user.id, "message": "hello", "source_service": "brain"})
    assert r.status_code == 204
    assert tg.fake.sent()[-1]["text"] == "hello"


def test_push_with_no_reachable_channel_returns_503(client, device):
    user, _, _ = device  # earshot offline, no Telegram adapter registered
    r = client.post("/api/internal/push", headers=INTERNAL,
                    json={"user_id": user.id, "message": "hello", "source_service": "brain"})
    assert r.status_code == 503


def test_push_rejects_bad_key(client, device):
    user, _, _ = device
    r = client.post("/api/internal/push", headers={"X-Hippo-API-Key": "nope"},
                    json={"user_id": user.id, "message": "x", "source_service": "brain"})
    assert r.status_code == 401


def test_traffic_counts_family_inbound(client, tg, session, services):
    user, family = make_member(session)
    with patch("app.services.dispatch_service.detect_intent", return_value=None), \
         patch("app.services.chat_service.llm_chat_reply", return_value="ok"):
        for i in range(3):
            tg.handle_update(tg_message(f"msg {i}", user_id=111))
    r = client.get(f"/api/internal/traffic/{family.id}", headers=INTERNAL)
    assert r.json()["message_count"] == 3


def test_location_heartbeat_no_longer_crashes(client):
    r = client.post("/api/internal/location_heartbeat", headers=INTERNAL, json={"interval_seconds": 30})
    assert r.status_code == 204


@pytest.mark.parametrize("text,intent", [
    ("知道了", "acknowledge_reminder"),
    ("好的", "acknowledge_reminder"),
    ("等一下再提醒", "snooze_thread"),
    ("不用了", "dismiss_thread"),
])
def test_match_spoken_action(text, intent):
    actions = [{"label": "a", "intent": "acknowledge_reminder", "entities": {"short_id": 1}},
               {"label": "b", "intent": "snooze_thread", "entities": {"short_id": 1}},
               {"label": "c", "intent": "dismiss_thread", "entities": {"short_id": 1}}]
    assert match_spoken_action(text, actions).intent == intent


def test_long_sentence_is_not_an_ack():
    actions = [{"label": "a", "intent": "acknowledge_reminder"}]
    assert match_spoken_action("好的那你再帮我记一下明天要去银行办卡", actions) is None


def test_speakable_strips_markup():
    assert speakable("✅ **Done** see https://x.y") == "Done see"
