"""AI routing: local (Earshot's Qwen) vs cloud, no silent fallback, Earshot auto-start."""

import json
from unittest.mock import patch

import httpx
import pytest

from app.core.config import get_settings
from app.services import ai_client, ai_settings, chat_service, earshot_launcher


@pytest.fixture
def local(session, monkeypatch):
    ai_settings.set_mode(session, "chat", "local")
    monkeypatch.setattr(get_settings(), "earshot_llm_key", "llm-key")
    return session


def _ok(content):
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content}}]})


def test_local_call_goes_to_earshot_with_key_and_schema(local):
    calls = []

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append((url, json, headers))
        return _ok('{"intent": "add_thread"}')

    with patch("app.services.ai_client.httpx.post", fake_post):
        out = ai_client.chat([{"role": "system", "content": "classify"}, {"role": "user", "content": "记一下"}],
                             json_schema={"name": "x", "schema": {"type": "object"}})
    assert json.loads(out) == {"intent": "add_thread"}
    url, body, headers = calls[0]
    assert url.endswith("/v1/chat/completions")
    assert headers["Authorization"] == "Bearer llm-key"
    assert body["response_format"] == {"type": "json_object"}
    assert "shaped like this" in body["messages"][0]["content"]


def test_local_unavailable_never_falls_back_to_cloud(local, monkeypatch):
    monkeypatch.setattr(get_settings(), "openai_api_key", "sk-would-be-cloud")

    def refused(*a, **kw):
        raise httpx.ConnectError("refused")

    with patch("app.services.ai_client.httpx.post", refused), \
            patch("app.services.earshot_launcher.ensure_local", return_value=False) as ensure, \
            patch("app.services.ai_client._cloud") as cloud:
        with pytest.raises(ai_client.LocalUnavailable):
            ai_client.chat([{"role": "user", "content": "hi"}])
        reply = chat_service.llm_chat_reply(local, None, get_settings(), current_text="hi")
    assert reply == ai_client.LOCAL_UNAVAILABLE
    assert ensure.called and not cloud.called


def test_local_retries_after_starting_earshot(local):
    answers = iter([httpx.ConnectError("refused"), _ok("你好")])

    def flaky(*a, **kw):
        r = next(answers)
        if isinstance(r, Exception):
            raise r
        return r

    with patch("app.services.ai_client.httpx.post", flaky), \
            patch("app.services.earshot_launcher.ensure_local", return_value=True):
        assert ai_client.chat([{"role": "user", "content": "hi"}]) == "你好"


def test_ensure_local_starts_the_enabled_unit(monkeypatch):
    monkeypatch.setattr(get_settings(), "earshot_llm_key", "llm-key")
    health = iter([None, None, {"llm_ready": False}, {"llm_ready": True, "model": "qwen2.5-3b"}])
    started = []

    def fake_run(cmd, **kw):
        started.append(cmd)

        class R:
            stdout = "enabled\n" if "is-enabled" in cmd else ""
        return R()

    with patch("app.services.earshot_launcher.health", lambda: next(health)), \
            patch("app.services.earshot_launcher.subprocess.run", fake_run), \
            patch("app.services.earshot_launcher.time.sleep", lambda s: None):
        assert earshot_launcher.ensure_local(timeout=30)
    assert ["systemctl", "--user", "start", "earshot-headless.service"] in started


def test_cloud_mode_uses_openai(session, monkeypatch):
    ai_settings.set_mode(session, "chat", "cloud")
    with patch("app.services.ai_client._cloud", return_value="cloud answer") as cloud, \
            patch("app.services.ai_client._local") as local_call:
        assert ai_client.chat([{"role": "user", "content": "hi"}]) == "cloud answer"
    assert cloud.called and not local_call.called


def test_unknown_feature_or_mode_is_refused(session):
    with pytest.raises(ValueError):
        ai_settings.set_mode(session, "vision", "gpu")
    with pytest.raises(ValueError):
        ai_settings.set_mode(session, "telepathy", "local")


def test_every_feature_offers_local_and_cloud():
    for name, f in ai_settings.FEATURES.items():
        assert f["local"] and f["cloud"], name


# ── Speech to text (setting "stt") ────────────────────────────────────────────

def test_local_stt_goes_to_earshots_recognizer(session, monkeypatch):
    from app.services import stt_service
    ai_settings.set_mode(session, "stt", "local")
    monkeypatch.setattr(get_settings(), "stt_provider", "openai")
    monkeypatch.setattr(get_settings(), "earshot_llm_key", "llm-key")
    calls = []

    def fake_post(url, files=None, headers=None, timeout=None):
        calls.append((url, files, headers))
        return httpx.Response(200, json={"text": "明天早上八点提醒我给妈妈打电话"})

    with patch("app.services.stt_service.httpx.post", fake_post):
        text = stt_service.transcribe_audio_bytes(b"OggS...", "voice.ogg", "audio/ogg")
    assert text == "明天早上八点提醒我给妈妈打电话"
    url, files, headers = calls[0]
    assert url.endswith("/v1/audio/transcriptions")
    assert files["file"][1] == b"OggS..."
    assert headers["Authorization"] == "Bearer llm-key"


def test_local_stt_unavailable_is_not_sent_to_the_cloud(session, monkeypatch):
    from app.services import stt_service
    ai_settings.set_mode(session, "stt", "local")
    monkeypatch.setattr(get_settings(), "stt_provider", "openai")
    urls = []

    def refused(url, **kw):
        urls.append(url)
        raise httpx.ConnectError("refused")

    with patch("app.services.stt_service.httpx.post", refused), \
            patch("app.services.earshot_launcher.ensure_local", return_value=False):
        with pytest.raises(ai_client.LocalUnavailable):
            stt_service.transcribe_audio_bytes(b"OggS...", "voice.ogg", "audio/ogg")
    assert urls and all("openai.com" not in u for u in urls)
