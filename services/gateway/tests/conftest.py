"""Shared fixtures: temp SQLite DB, fake Telegram Bot API, mocked skill services.

Environment is pinned *before* the app is imported so a developer's real .env
(OpenAI key, bot token) never leaks into tests.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

import httpx
import pytest

_TMP = tempfile.mkdtemp(prefix="hippo-gw-test-")
os.environ.update({
    "DATABASE_URL": f"sqlite:///{_TMP}/test.db",
    "HIPPO_DISABLE_CHANNELS": "1",
    "TELEGRAM_BOT_TOKEN": "",
    "OPENAI_API_KEY": "",
    "INTENT_OPENAI_API_KEY": "",
    "STT_PROVIDER": "mock",
    "BRAIN_API_KEY": "",
    "BRAIN_URL": "",
    "HIPPO_INTERNAL_KEY": "internal-key",
    "THREAD_API_KEY": "thread-key",
    "OURCENTS_API_KEY": "ourcents-key",
    "DISPATCH_ENABLED": "true",
    "SECRET_KEY": "test-secret",
    "ADMIN_USERNAME": "admin",
    "ADMIN_PASSWORD": "pw",
    "EARSHOT_URL": "http://127.0.0.1:9",   # never the real Earshot
    "EARSHOT_LLM_KEY": "",
})
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.core.security as _security  # noqa: E402
_security.PBKDF2_ITERATIONS = 1000  # fast password hashing in tests
from sqlmodel import SQLModel  # noqa: E402

from app.db.session import engine, new_session  # noqa: E402
from app.services import delivery_service  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db():
    SQLModel.metadata.drop_all(engine)
    SQLModel.metadata.create_all(engine)
    from app.db.seed import seed_data
    seed_data()
    from app.services import account_bot_service, pending_sessions
    pending_sessions._store.clear()
    account_bot_service._pending_confirmations.clear()
    for name in list(delivery_service._channels):
        delivery_service.unregister_channel(name)
    yield


@pytest.fixture
def session():
    with new_session() as s:
        yield s


class FakeTelegram:
    """Records Bot API calls and answers like Telegram would."""

    BOT_ID = 999

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self._next_id = 1000

    def handler(self, request: httpx.Request) -> httpx.Response:
        if "/file/bot" in request.url.path:
            return httpx.Response(200, content=b"OggS-fake-audio")
        method = request.url.path.rsplit("/", 1)[-1]
        body = json.loads(request.content or b"{}")
        self.calls.append((method, body))
        if method == "getMe":
            result = {"id": self.BOT_ID, "is_bot": True, "username": "hippo_test_bot"}
        elif method == "sendMessage":
            self._next_id += 1
            result = {"message_id": self._next_id}
        elif method == "getFile":
            result = {"file_id": body.get("file_id"), "file_path": "voice/file_1.oga"}
        elif method == "getUpdates":
            result = []
        else:
            result = True
        return httpx.Response(200, json={"ok": True, "result": result})

    def sent(self, method: str = "sendMessage") -> list[dict]:
        return [b for m, b in self.calls if m == method]


@pytest.fixture
def tg():
    """A TelegramChannel wired to FakeTelegram and registered for delivery."""
    from app.channels.telegram import TelegramChannel
    fake = FakeTelegram()
    client = httpx.Client(transport=httpx.MockTransport(fake.handler))
    ch = TelegramChannel("TEST:TOKEN", http=client)
    ch.connect()
    delivery_service.register_channel(ch)
    ch.fake = fake
    return ch


@pytest.fixture
def services(monkeypatch):
    """Mock /hippo/execute of the skill services. Returns the list of payloads sent."""
    class Calls(list):
        replies: dict[str, dict]

    calls = Calls()
    replies: dict[str, dict] = {}

    def fake_call(service, payload, timeout=15.0):
        calls.append(payload)
        return replies.get(payload["intent"], {"status": "success", "message": f"OK {payload['intent']}"})

    monkeypatch.setattr("app.services.dispatch_service.call_service", fake_call)
    calls.replies = replies
    return calls


_update_id = [0]


def tg_message(text=None, user_id=111, chat_id=None, chat_type="private", message_id=None,
               username="alice", first_name="Alice", **extra) -> dict:
    _update_id[0] += 1
    chat_id = chat_id if chat_id is not None else user_id
    msg = {
        "message_id": message_id or _update_id[0],
        "from": {"id": user_id, "is_bot": False, "first_name": first_name, "username": username},
        "chat": {"id": chat_id, "type": chat_type, "title": "Family" if chat_type != "private" else None},
        "date": 0,
        **extra,
    }
    if text is not None:
        msg["text"] = text
    return {"update_id": _update_id[0], "message": msg}


def make_member(session, tg_user_id=111, name="Alice", role="user", family_name="Zhang"):
    """Create family (if needed) + user + Telegram binding directly."""
    from app.repositories import account_repository as repo
    fams = repo.list_families(session)
    family = fams[0] if fams else repo.create_family(session, family_name)
    user = repo.create_user(session, display_name=name, family_id=family.id, role=role)
    repo.bind_channel(session, user.id, "telegram", str(tg_user_id), chat_id=str(tg_user_id),
                      username=name.lower())
    return user, family
