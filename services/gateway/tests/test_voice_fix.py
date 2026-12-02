"""Voice messages: local recognition, then the cloud fixes names / English words (switch voice_fix)."""

import json
from types import SimpleNamespace
from unittest.mock import patch

from app.repositories import chat_repository as chats
from app.services import ai_settings, stt_service
from tests.conftest import make_member


def _fake_openai(answer):
    seen = {}

    class Fake:
        def __init__(self, **kw):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        def create(self, **kw):
            seen.update(kw)
            if isinstance(answer, Exception):
                raise answer
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({"text": answer})))])
    return Fake, seen


def _settings(**kw):
    return SimpleNamespace(openai_api_key="sk-test", **kw)


def test_fix_uses_known_names_and_family(session):
    make_member(session, name="Richard")
    chats.set_state(session, "known_names", "Anna李 (Anna Li, the speaker's wife)\n")
    fake, seen = _fake_openai("Anna李下周四从北京回到美国，Anna李是我的 wife")
    with patch("openai.OpenAI", fake), patch.object(stt_service, "get_settings", lambda: _settings()):
        out = stt_service.fix_text("安娜里下周四从北京回到美国安娜里是我的 wife")
    assert out.startswith("Anna李")
    system = seen["messages"][0]["content"]
    assert "Anna李" in system and "Richard" in system and seen["model"] == stt_service.FIX_MODEL


def test_fix_keeps_text_on_failure_or_rewrite(session):
    text = "安娜里下周四从北京回家"
    for answer in (RuntimeError("offline"), "", "完全不同的一大段内容" * 10):
        fake, _ = _fake_openai(answer)
        with patch("openai.OpenAI", fake), patch.object(stt_service, "get_settings", lambda: _settings()):
            assert stt_service.fix_text(text) == text


def test_switch_is_on_by_default(session):
    assert ai_settings.mode(session, "voice_fix") == "cloud"


def test_two_recognizers_are_compared(session):
    fake, seen = _fake_openai("David 张明年要参加 CES")
    with patch("openai.OpenAI", fake), patch.object(stt_service, "get_settings", lambda: _settings()):
        out = stt_service.fix_text("David John 明年要参加 C E S", "david张明年要参加CES。")
    assert out == "David 张明年要参加 CES"
    assert "Two different recognizers" in seen["messages"][0]["content"]
    assert json.loads(seen["messages"][1]["content"]) == {"A": "David John 明年要参加 C E S", "B": "david张明年要参加CES。"}
