"""Telegram channel: invites, private/group messages, voice, photos, buttons."""

from unittest.mock import patch

from conftest import make_member, tg_message

from app.models.account import HippoUser
from app.repositories import account_repository as repo
from app.services.account_bot_service import create_invite
from app.services.dispatch_service import NOT_REGISTERED


def _texts(tg):
    return [m["text"] for m in tg.fake.sent()]


def test_bootstrap_admin_via_deep_link(tg, session):
    family = repo.create_family(session, "Zhang")
    token, link = create_invite(session, family.id, "system", "Richard", role="admin")
    assert link == f"https://t.me/hippo_test_bot?start={token}"

    tg.handle_update(tg_message(f"/start {token}", user_id=111, username="richard", first_name="R"))

    user = repo.get_user_by_binding(session, "telegram", "111")
    assert user is not None and user.role == "admin" and user.family_id == family.id
    assert user.display_name == "Richard"
    assert "admin" in _texts(tg)[-1]
    assert repo.get_invite_token(session, token).status == "used"

    # The same link cannot be used twice
    tg.handle_update(tg_message(f"/start {token}", user_id=222))
    assert "already been used" in _texts(tg)[-1]
    assert repo.get_user_by_binding(session, "telegram", "222") is None


def test_unknown_user_is_told_to_get_an_invite(tg, services):
    tg.handle_update(tg_message("hello", user_id=555))
    assert _texts(tg)[-1] == NOT_REGISTERED
    assert services == []


def test_registered_user_message_reaches_skill_with_user_id(tg, session, services):
    user, family = make_member(session)
    with patch("app.services.dispatch_service.detect_intent",
               return_value={"intent": "add_reminder", "entities": {}}):
        tg.handle_update(tg_message("明天早上9点提醒我交水费", user_id=111))

    payload = services[-1]
    assert payload["intent"] == "add_reminder"
    assert payload["user_id"] == user.id
    assert payload["family_id"] == family.id
    assert payload["source"] == "telegram"
    assert payload["entities"]["title"] == "明天早上9点提醒我交水费"
    assert "whatsapp_id" not in payload
    assert _texts(tg)[-1] == "OK add_reminder"


def test_duplicate_update_is_dispatched_once(tg, session, services):
    make_member(session)
    upd = tg_message("记一下 买牛奶", user_id=111, message_id=42)
    with patch("app.services.dispatch_service.detect_intent",
               return_value={"intent": "add_thread", "entities": {"content": "买牛奶"}}):
        tg.handle_update(upd)
        tg.handle_update(upd)
    assert len(services) == 1


def test_voice_message_is_transcribed(tg, session, services):
    make_member(session)
    with patch("app.services.stt_service.transcribe_audio_bytes", return_value="午饭花了35") as stt, \
         patch("app.services.dispatch_service.detect_intent",
               return_value={"intent": "add_expense", "entities": {"amount": 35}}):
        tg.handle_update(tg_message(user_id=111, voice={"file_id": "F1", "mime_type": "audio/ogg", "duration": 2}))
    stt.assert_called_once()
    assert services[-1]["intent"] == "add_expense"
    assert _texts(tg)[-1].startswith("🎙 \"午饭花了35\"")


def test_photo_goes_to_receipt_pipeline(tg, session, services):
    make_member(session)
    tg.handle_update(tg_message(user_id=111, caption="超市",
                                photo=[{"file_id": "small", "file_size": 10, "width": 90},
                                       {"file_id": "big", "file_size": 999, "width": 1280}]))
    payload = services[-1]
    assert payload["intent"] == "process_receipt_image"
    assert payload["entities"]["caption"] == "超市"
    assert payload["entities"]["mime_type"] == "image/jpeg"
    assert ("getFile", {"file_id": "big"}) in tg.fake.calls


def test_group_only_answers_when_addressed(tg, session, services):
    make_member(session, role="admin")
    group_id = -1001
    with patch("app.services.dispatch_service.detect_intent", return_value=None), \
         patch("app.services.chat_service.llm_chat_reply", return_value="hi there"):
        tg.handle_update(tg_message("今天吃什么", user_id=111, chat_id=group_id, chat_type="supergroup"))
        assert tg.fake.sent() == []
        tg.handle_update(tg_message("@hippo_test_bot 今天吃什么", user_id=111, chat_id=group_id,
                                    chat_type="supergroup"))
    assert _texts(tg)[-1] == "hi there"
    assert tg.fake.sent()[-1]["chat_id"] == str(group_id)

    # Strangers in the group are ignored, even when they mention the bot
    n = len(tg.fake.sent())
    tg.handle_update(tg_message("@hippo_test_bot hi", user_id=777, chat_id=group_id, chat_type="supergroup"))
    assert len(tg.fake.sent()) == n


def test_bindfamily_routes_family_pushes_to_group(tg, session):
    admin, family = make_member(session, role="admin")
    tg.handle_update(tg_message("/bindfamily", user_id=111, chat_id=-2002, chat_type="group"))
    assert repo.get_family_group(session, family.id).chat_id == "-2002"

    from app.channels.base import Outbound
    from app.services.delivery_service import deliver_to_family
    assert deliver_to_family(session, family.id, Outbound("家庭通知")) == ["telegram:group"]
    assert tg.fake.sent()[-1]["chat_id"] == "-2002"


def test_reminder_buttons_execute_the_action(tg, session, services):
    user, _ = make_member(session)
    from app.channels.base import Action, Outbound
    from app.services.delivery_service import deliver_to_user
    push = Outbound("交水费", kind="reminder", actions=[
        Action("✅ Done", intent="acknowledge_reminder", entities={"short_id": 3}),
        Action("⏰ In 10 min", intent="snooze_thread", entities={"short_id": 3, "delay_minutes": 10}),
    ])
    assert deliver_to_user(session, user.id, push) == ["telegram"]
    sent = tg.fake.sent()[-1]
    buttons = sent["reply_markup"]["inline_keyboard"][0]
    assert [b["text"] for b in buttons] == ["✅ Done", "⏰ In 10 min"]

    tg.handle_update({"update_id": 90001, "callback_query": {
        "id": "cb1", "from": {"id": 111, "first_name": "Alice"}, "data": buttons[1]["callback_data"],
        "message": {"message_id": 5, "chat": {"id": 111, "type": "private"}},
    }})
    assert services[-1]["intent"] == "snooze_thread"
    assert services[-1]["entities"] == {"short_id": 3, "delay_minutes": 10}
    assert any(m == "editMessageText" for m, _ in tg.fake.calls)


def test_admin_invite_command_returns_deep_link(tg, session):
    make_member(session, role="admin")
    tg.handle_update(tg_message("/invite 小明", user_id=111))
    assert "https://t.me/hippo_test_bot?start=HIPPO-" in _texts(tg)[-1]

    tg.handle_update(tg_message("/invite Bob", user_id=111))
    token = [t for t in repo.list_invite_tokens(session) if t.invitee_name == "Bob"][0]
    tg.handle_update(tg_message(f"/start {token.token_id}", user_id=333, username="bob"))
    bob = repo.get_user_by_binding(session, "telegram", "333")
    assert bob.role == "user" and bob.display_name == "Bob"


def test_non_admin_cannot_invite(tg, session):
    make_member(session, role="user")
    tg.handle_update(tg_message("/invite Eve", user_id=111))
    assert _texts(tg)[-1] == "❌ Admin only."


def test_earshot_pairing_command(tg, session):
    user, _ = make_member(session)
    tg.handle_update(tg_message("/earshot kitchen", user_id=111))
    text = _texts(tg)[-1]
    assert "HIPPO_DEVICE_ID=kitchen" in text and "HIPPO_DEVICE_KEY=esk_" in text
    key = text.split("HIPPO_DEVICE_KEY=")[1].split()[0]
    assert repo.verify_device(session, "kitchen", key).user_id == user.id
    assert session.get(HippoUser, user.id) is not None
