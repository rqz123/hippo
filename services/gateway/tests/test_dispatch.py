"""Channel-neutral dispatch: multi-turn pending sessions, cancel, retries."""

from unittest.mock import patch

from conftest import make_member

import app.services.pending_sessions as ps
from app.channels.base import Inbound
from app.services.dispatch_service import dispatch


def _inbound(user, text, chat_type="private", chat_id="111"):
    return Inbound(channel="telegram", chat_id=chat_id, sender_address="111", user_id=user.id,
                   text=text, chat_type=chat_type)


def test_insufficient_data_then_followup_completes(session, services):
    user, _ = make_member(session)
    services.replies["add_expense"] = {"status": "error", "error_code": "INSUFFICIENT_DATA",
                                       "message": "How much?"}
    with patch("app.services.dispatch_service.detect_intent",
               return_value={"intent": "add_expense", "entities": {}}):
        out = dispatch(session, _inbound(user, "花了餐"))
    assert out[0].text == "How much?"
    assert ps.get(user.id).intent == "add_expense"

    services.replies["add_expense"] = {"status": "success", "message": "Recorded ¥35"}
    with patch("app.services.dispatch_service.extract_entities", return_value={"amount": 35}):
        out = dispatch(session, _inbound(user, "35"))
    assert out[0].text == "Recorded ¥35"
    assert services[-1]["entities"] == {"amount": 35}
    assert ps.get(user.id) is None


def test_cancel_clears_pending(session, services):
    user, _ = make_member(session)
    ps.save(user.id, "add_expense", {}, {"name": "OurCents", "url": "x", "api_key": "k"})
    out = dispatch(session, _inbound(user, "算了"))
    assert out[0].text.startswith("Cancelled")
    assert ps.get(user.id) is None
    assert services == []


def test_new_intent_drops_pending(session, services):
    user, _ = make_member(session)
    ps.save(user.id, "add_expense", {}, {"name": "OurCents", "url": "x", "api_key": "k"})
    with patch("app.services.dispatch_service.detect_intent",
               return_value={"intent": "list_reminders", "entities": {}}):
        dispatch(session, _inbound(user, "我有什么提醒"))
    assert services[-1]["intent"] == "list_reminders"
    assert ps.get(user.id) is None


def test_max_retries_gives_up(session, services):
    user, _ = make_member(session)
    s = ps.save(user.id, "add_expense", {}, {"name": "OurCents", "url": "x", "api_key": "k"})
    s.retries = ps.MAX_RETRIES
    with patch("app.services.dispatch_service.extract_entities", return_value={}):
        out = dispatch(session, _inbound(user, "嗯嗯"))
    assert "start over" in out[0].text
    assert services == []


def test_group_pending_is_separate_from_private(session, services):
    user, _ = make_member(session)
    ps.save(user.id, "add_expense", {}, {"name": "OurCents", "url": "x", "api_key": "k"})
    with patch("app.services.dispatch_service.detect_intent", return_value=None), \
         patch("app.services.chat_service.llm_chat_reply", return_value="hi"):
        out = dispatch(session, _inbound(user, "35", chat_type="group", chat_id="-5"))
    assert out[0].text == "hi"            # group message is not the private follow-up
    assert ps.get(user.id) is not None


def test_short_affirmative_acknowledges_reminder(session, services):
    user, _ = make_member(session)
    with patch("app.services.dispatch_service.detect_intent", return_value=None), \
         patch("app.services.dispatch_service.is_affirmative", return_value=True):
        dispatch(session, _inbound(user, "好的"))
    assert services[-1]["intent"] == "acknowledge_reminder"


def test_skill_down_gives_a_reply(session, monkeypatch):
    user, _ = make_member(session)
    monkeypatch.setattr("app.services.dispatch_service.call_service", lambda *a, **k: None)
    with patch("app.services.dispatch_service.detect_intent",
               return_value={"intent": "list_reminders", "entities": {}}):
        out = dispatch(session, _inbound(user, "提醒"))
    assert "not responding" in out[0].text
