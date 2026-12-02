"""One place for every AI feature's local / cloud choice.

Local = on this machine (private): Earshot's loaded Qwen for language, other local
models for the rest. Cloud = OpenAI. Every AI feature Hippo uses must be listed in
FEATURES and read its choice here — new features included.

"chat" (understanding + answering, Telegram and Earshot alike) is the same setting as
Earshot's Local/Cloud switch: the two are synced over the Earshot socket, the newer
change wins (``at`` = epoch seconds of the change).

Stored in gateway_state["ai_settings"]: {"chat": {"mode": "local", "at": 1764400000.0}, ...}
"""

from __future__ import annotations

import json
import logging
import time
from typing import Optional

from sqlmodel import Session

from app.repositories import chat_repository as chats

logger = logging.getLogger("hippo.ai")

_KEY = "ai_settings"

# feature -> what it is, which modes exist today, the default
FEATURES: dict[str, dict] = {
    "chat": {"label": "Understanding & answers (Telegram + Earshot)", "local": True, "cloud": True, "default": "local",
             "synced": "earshot", "local_note": "Earshot's Qwen (this device)", "cloud_note": "OpenAI"},
    "stt": {"label": "Telegram voice to text", "local": True, "cloud": True, "default": "local",
            "local_note": "Earshot's speech recognizer (this device)", "cloud_note": "OpenAI gpt-4o-mini-transcribe"},
    # A switch: "cloud" = on. The local recognizer turns English words and names into Chinese
    # sound-alikes ("Anna李" -> "安娜里"); GPT-5.6 Terra fixes the text (2026-12-01: right in
    # both test messages). Only the recognized text is sent, never the audio.
    "voice_fix": {"label": "Cloud fix of voice messages", "kind": "switch", "local": True, "cloud": True,
                  "default": "cloud",
                  "local_note": "Off: voice messages as the local recognizer heard them",
                  "cloud_note": "On: the recognized text (not the audio) is corrected by OpenAI GPT-5.6 Terra, "
                                "using the names Hippo knows"},
    "vision": {"label": "Receipt reading", "local": True, "cloud": True, "default": "local",
               "local_note": "OCR on this device + Earshot's Qwen", "cloud_note": "OpenAI GPT-5.6 Terra"},
    # A switch, not a choice of reader: "local" = off, "cloud" = on. Off: the receipts the local
    # reader is unsure of are only marked, and a person asks for the cloud check per receipt.
    "receipt_check": {"label": "Cloud check of unsure receipts", "kind": "switch", "local": True, "cloud": True,
                      "default": "local",
                      "local_note": "Off: unsure receipts are marked; you choose which ones to check with GPT-5.6 Terra",
                      "cloud_note": "On: receipts the local reader is unsure of are sent to OpenAI GPT-5.6 Terra"},
    "embedding": {"label": "Memory search (embeddings)", "local": True, "cloud": True, "default": "local",
                  "local_note": "Multilingual MiniLM (this device)", "cloud_note": "OpenAI text-embedding-3-small"},
}
MODES = ("local", "cloud")


def _load(session: Session) -> dict:
    try:
        return json.loads(chats.get_state(session, _KEY) or "{}")
    except ValueError:
        return {}


def get(session: Session, feature: str) -> tuple[str, float]:
    """(mode, at) of a feature."""
    f = FEATURES[feature]
    cur = _load(session).get(feature) or {}
    mode = cur.get("mode")
    if mode not in MODES or not f.get(mode):
        mode = f["default"]
    return mode, float(cur.get("at") or 0)


def mode(session: Session, feature: str) -> str:
    return get(session, feature)[0]


def all_settings(session: Session) -> dict:
    return {k: get(session, k)[0] for k in FEATURES}


def set_mode(session: Session, feature: str, value: str, at: Optional[float] = None,
             from_device: Optional[str] = None) -> bool:
    """Store a choice; returns True when it changed. Changes of "chat" made in Hippo are sent
    to the Earshot devices; one coming from a device is not sent back to it."""
    if feature not in FEATURES or value not in MODES or not FEATURES[feature].get(value):
        raise ValueError(f"{feature}: {value} is not available")
    data = _load(session)
    old = (data.get(feature) or {}).get("mode")
    at = at if at is not None else time.time()
    data[feature] = {"mode": value, "at": at}
    chats.set_state(session, _KEY, json.dumps(data))
    if old != value:
        logger.info("AI %s → %s%s", feature, value, f" (from {from_device})" if from_device else "")
        if FEATURES[feature].get("synced") == "earshot" and from_device is None:
            from app.services import delivery_service
            ch = delivery_service.get_channel("earshot")
            if ch is not None:
                ch.broadcast({"type": "settings", "answer_ai": value, "at": at})
    return old != value


def sync_from_device(session: Session, device_id: str, state: dict) -> Optional[dict]:
    """A device reported its Local/Cloud switch. The newer side wins: adopt the device's value,
    or return the settings frame that brings the device up to date."""
    dev_mode, dev_at = state.get("answer_ai"), float(state.get("answer_ai_at") or 0)
    if dev_mode not in MODES:
        return None
    cur, cur_at = get(session, "chat")
    if dev_mode == cur:
        return None
    if dev_at >= cur_at:
        set_mode(session, "chat", dev_mode, at=dev_at, from_device=device_id)
        return None
    return {"type": "settings", "answer_ai": cur, "at": cur_at}
