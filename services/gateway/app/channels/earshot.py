"""Earshot voice channel (local voice device on the same machine / LAN).

Earshot with Connect to Hippo on is Hippo's ears and mouth: its Conversation mode sends every
question to ``POST /api/channels/earshot/ask`` and speaks (or shows) Hippo's reply the
way Earshot does it (Earshot's own models do not answer). The device keeps a WebSocket
open to ``/api/channels/earshot/ws`` while the setting is on and reports its state
(mode, session, Local/Cloud AI switch, model) on it. ``send`` writes a ``say`` frame only
while the device accepts pushes (a Conversation session with Connect to Hippo runs); otherwise it
raises ChannelUnavailable and the push reaches Telegram only. The speaker is always the
device's owner.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from typing import Any, Optional

from app.channels.base import Action, ChannelUnavailable, Outbound

logger = logging.getLogger("hippo.earshot")

# Spoken answers to a pushed reminder ("知道了" within a few seconds of it being read).
_SNOOZE = ("稍后", "等会", "等一下", "一会", "晚点", "待会", "过会", "分钟后", "再提醒", "later", "snooze",
           "remind me again")
_DISMISS = ("不用", "忽略", "算了", "不要", "取消", "dismiss", "skip", "never mind")
_ACK = ("知道", "好的", "好", "收到", "完成", "做完", "搞定", "嗯", "行", "ok", "okay", "got it", "done", "yes")


def match_spoken_action(text: str, actions: list[dict]) -> Optional[Action]:
    """Map a short spoken answer onto one of a pushed message's actions."""
    if not actions or not text:
        return None
    t = re.sub(r"[\s，。,.!！?？]", "", text.lower())
    if len(t) > 16:  # a real sentence, not a quick answer
        return None
    by_intent = {a.get("intent"): a for a in actions}
    for words, intent in ((_SNOOZE, "snooze_thread"), (_DISMISS, "dismiss_thread"), (_ACK, "acknowledge_reminder")):
        if any(w.replace(" ", "") in t for w in words) and intent in by_intent:
            return Action.from_dict(by_intent[intent])
    return None


def speakable(text: str) -> str:
    """Drop things that read badly aloud (emoji, markdown, bare URLs)."""
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[*_`#>\[\]]", "", text)
    text = re.sub(r"[\U0001F000-\U0001FAFF☀-➿️]", "", text)
    return re.sub(r"[ \t]+", " ", text).strip()


class EarshotChannel:
    name = "earshot"

    def __init__(self) -> None:
        self._conns: dict[str, tuple[Any, asyncio.AbstractEventLoop]] = {}
        self._states: dict[str, dict] = {}   # device id -> last "state" frame (+ "seen")
        self._lock = threading.Lock()

    def attach(self, device_id: str, ws: Any, loop: asyncio.AbstractEventLoop) -> None:
        with self._lock:
            self._conns[device_id] = (ws, loop)
        logger.info("Earshot device %s connected", device_id)

    def detach(self, device_id: str, ws: Any) -> None:
        with self._lock:
            cur = self._conns.get(device_id)
            if cur and cur[0] is ws:
                del self._conns[device_id]
                self._states.pop(device_id, None)
        logger.info("Earshot device %s disconnected", device_id)

    def is_online(self, device_id: str) -> bool:
        return device_id in self._conns

    def update_state(self, device_id: str, state: dict) -> None:
        state = {k: v for k, v in state.items() if k != "type"}
        state["seen"] = time.time()
        self._states[device_id] = state

    def device_state(self, device_id: str) -> Optional[dict]:
        return self._states.get(device_id)

    def _send_frame(self, device_id: str, frame: dict) -> bool:
        conn = self._conns.get(device_id)
        if conn is None:
            return False
        ws, loop = conn
        asyncio.run_coroutine_threadsafe(ws.send_json(frame), loop)
        return True

    def broadcast(self, frame: dict) -> int:
        """Send a frame (e.g. a settings change) to every connected device."""
        return sum(self._send_frame(d, frame) for d in list(self._conns))

    def send(self, chat_id: str, msg: Outbound, message_id: int) -> Optional[str]:
        conn = self._conns.get(chat_id)
        if conn is None:
            raise ChannelUnavailable("device offline")
        if not (self._states.get(chat_id) or {}).get("accepting_pushes"):
            raise ChannelUnavailable("no Conversation session with Connect to Hippo running")
        ws, loop = conn
        frame = {
            "type": "say",
            "id": message_id,
            "text": speakable(msg.text),
            "display": msg.text,
            "kind": msg.kind,
            "actions": [a.label for a in msg.actions],
        }
        fut = asyncio.run_coroutine_threadsafe(ws.send_json(frame), loop)
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is not loop:  # never block the loop that has to do the sending
            try:
                fut.result(timeout=5)
            except Exception as exc:
                raise ChannelUnavailable(f"send failed: {exc}") from exc
        return f"es:{message_id}"

    def status(self) -> dict:
        online = sorted(self._conns)
        return {"ok": bool(online), "detail": f"{len(online)} device(s) online: {', '.join(online) or '-'}",
                "online": online, "devices": {d: self._states.get(d) for d in online}}
