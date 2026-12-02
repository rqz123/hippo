"""Telegram Bot channel (long polling — no public URL needed).

- A background thread long-polls ``getUpdates``; the offset is persisted so a restart
  never replays old messages.
- Updates are processed on a small worker pool; messages of one chat stay in order.
- Private chats: every message is for Hippo.
  Groups: only commands, @mentions and replies to the bot are handled (other messages
  are just logged for family-traffic counting — Telegram only delivers them when the
  bot's privacy mode is disabled in @BotFather).
- Voice notes → STT → dispatch; photos → receipt pipeline.
- ``Outbound.actions`` become inline keyboard buttons. Callback data is
  ``a:<db message id>:<index>`` and the actions are stored on that message row, so
  buttons keep working after a restart.
"""

from __future__ import annotations

import logging
import os
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx

from app.channels.base import Action, ChannelUnavailable, Inbound, Outbound
from app.db.session import new_session
from app.models.account import HippoUser
from app.models.chat import Message
from app.repositories import account_repository as repo
from app.repositories import chat_repository as chats

logger = logging.getLogger("hippo.telegram")

_MAX_TEXT = 4096
_OFFSET_KEY = "telegram_offset"
# The menu: what a family uses every day. Other commands (/earshot, /invite, /users, …)
# still work and are listed by /help.
_COMMANDS = [
    ("today", "Today's schedule"),
    ("tomorrow", "Tomorrow's schedule"),
    ("week", "This week's schedule"),
    ("upcoming", "All coming reminders"),
    ("spent", "Spending this month and year"),
    ("threads", "My latest notes"),
    ("find", "Search notes"),
    ("help", "What Hippo can do"),
]


def _keep_voice_sample(raw: bytes, ext: str) -> None:
    """HIPPO_KEEP_VOICE=1 (testing speech recognition): keep a copy of each voice message in
    data/voice-samples/ (private, never committed). Off by default."""
    if os.environ.get("HIPPO_KEEP_VOICE") != "1":
        return
    try:
        folder = Path(__file__).resolve().parents[4] / "data" / "voice-samples"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{datetime.now():%Y%m%d-%H%M%S}.{ext}").write_bytes(raw)
    except OSError as exc:
        logger.warning("voice sample not kept: %s", exc)


class TelegramError(Exception):
    def __init__(self, code: Any, description: str):
        super().__init__(f"Telegram API error {code}: {description}")
        self.code = code
        self.description = description


class TelegramChannel:
    name = "telegram"

    def __init__(
        self,
        token: str,
        api_base: str = "https://api.telegram.org",
        poll_timeout: int = 30,
        http: Optional[httpx.Client] = None,
        workers: int = 4,
    ):
        self._base = f"{api_base.rstrip('/')}/bot{token}"
        self._file_base = f"{api_base.rstrip('/')}/file/bot{token}"
        self._poll_timeout = poll_timeout
        self._http = http or httpx.Client(timeout=poll_timeout + 15)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="tg")
        self._chat_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self.bot_id: Optional[int] = None
        self.username: Optional[str] = None
        self.last_poll_ok: Optional[datetime] = None
        self.last_error: Optional[str] = None

    # ── Bot API ──────────────────────────────────────────────────────────────

    def api(self, method: str, _timeout: Optional[float] = None, **params) -> Any:
        payload = {k: v for k, v in params.items() if v is not None}
        r = self._http.post(f"{self._base}/{method}", json=payload, timeout=_timeout or 20)
        try:
            data = r.json()
        except ValueError:
            raise TelegramError(r.status_code, r.text[:200])
        if not data.get("ok"):
            raise TelegramError(data.get("error_code"), data.get("description", ""))
        return data["result"]

    def download_file(self, file_id: str) -> bytes:
        info = self.api("getFile", file_id=file_id)
        r = self._http.get(f"{self._file_base}/{info['file_path']}", timeout=60)
        r.raise_for_status()
        return r.content

    # ── Lifecycle ────────────────────────────────────────────────────────────

    def connect(self) -> None:
        """getMe + command menu. Raises if the token is invalid."""
        me = self.api("getMe")
        self.bot_id, self.username = me["id"], me.get("username")
        try:
            self.api("deleteWebhook")  # getUpdates and webhooks are mutually exclusive
            self.api("setMyCommands", commands=[{"command": c, "description": d} for c, d in _COMMANDS])
        except TelegramError as exc:
            logger.warning("Telegram setup call failed: %s", exc)
        logger.info("Telegram bot @%s connected", self.username)

    def start(self) -> None:
        try:
            self.connect()
        except Exception as exc:
            self.last_error = f"connect failed: {exc}"
            logger.error("Telegram connect failed (will keep retrying): %s", exc)
        self._thread = threading.Thread(target=self._poll_loop, name="tg-poller", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._pool.shutdown(wait=False, cancel_futures=True)

    def status(self) -> dict:
        fresh = self.last_poll_ok is not None and (
            datetime.now(timezone.utc) - self.last_poll_ok
        ).total_seconds() < self._poll_timeout * 2 + 30
        detail = f"@{self.username}" if self.username else "not connected"
        if not fresh and self.last_error:
            detail += f" — {self.last_error}"
        return {"ok": bool(self.username) and fresh, "detail": detail, "username": self.username}

    def _poll_loop(self) -> None:
        with new_session() as s:
            offset = int(chats.get_state(s, _OFFSET_KEY, "0") or 0)
        backoff = 1.0
        while not self._stop.is_set():
            try:
                if self.username is None:
                    self.connect()
                updates = self.api(
                    "getUpdates",
                    _timeout=self._poll_timeout + 15,
                    offset=offset or None,
                    timeout=self._poll_timeout,
                    allowed_updates=["message", "callback_query"],
                )
                self.last_poll_ok = datetime.now(timezone.utc)
                self.last_error = None
                backoff = 1.0
                for upd in updates:
                    offset = max(offset, upd["update_id"] + 1)
                    self._submit(upd)
                if updates:
                    with new_session() as s:
                        chats.set_state(s, _OFFSET_KEY, str(offset))
            except Exception as exc:
                self.last_error = str(exc)[:200]
                logger.warning("Telegram poll error: %s (retry in %.0fs)", self.last_error, backoff)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 60)

    def _submit(self, upd: dict) -> None:
        chat_key = str(
            (upd.get("message") or {}).get("chat", {}).get("id")
            or ((upd.get("callback_query") or {}).get("message") or {}).get("chat", {}).get("id")
            or "?"
        )

        def run():
            with self._chat_locks[chat_key]:
                try:
                    self.handle_update(upd)
                except Exception:
                    logger.exception("Failed to handle Telegram update %s", upd.get("update_id"))

        self._pool.submit(run)

    # ── Inbound ──────────────────────────────────────────────────────────────

    def handle_update(self, upd: dict) -> None:
        """Process one Telegram Update synchronously (public for tests / tg-sim)."""
        if "callback_query" in upd:
            self._handle_callback(upd["callback_query"])
        elif "message" in upd:
            self._handle_message(upd["message"])

    def _addressed(self, m: dict, chat_type: str, text: str) -> tuple[bool, str]:
        """Is a group message meant for the bot? Returns (addressed, cleaned text)."""
        if chat_type == "private":
            return True, text
        uname = (self.username or "").lower()
        if text.startswith("/"):
            first = text.split(None, 1)[0]
            if "@" in first and first.split("@", 1)[1].lower() != uname:
                return False, text  # command for another bot
            return True, text
        if uname and f"@{uname}" in text.lower():
            idx = text.lower().index(f"@{uname}")
            cleaned = (text[:idx] + text[idx + len(uname) + 1:]).strip(" ,，:：")
            return True, cleaned
        reply_to = (m.get("reply_to_message") or {}).get("from") or {}
        if self.bot_id is not None and reply_to.get("id") == self.bot_id:
            return True, text
        return False, text

    def _handle_message(self, m: dict) -> None:
        from app.services.dispatch_service import dispatch
        from app.services.delivery_service import deliver_to_chat

        frm = m.get("from") or {}
        if not frm or frm.get("is_bot"):
            return
        chat = m.get("chat") or {}
        chat_id = str(chat.get("id"))
        chat_type = "private" if chat.get("type") == "private" else "group"
        sender_id = str(frm["id"])
        sender_name = " ".join(x for x in (frm.get("first_name"), frm.get("last_name")) if x) or frm.get("username")
        text = (m.get("text") or m.get("caption") or "").strip()

        voice = m.get("voice") or m.get("audio")
        photo_id, photo_mime = self._photo_ref(m)
        mtype = "voice" if voice else "image" if photo_id else "text"
        if mtype == "text" and not text:
            return  # stickers, joins, etc.

        with new_session() as s:
            binding = repo.get_binding(s, "telegram", sender_id)
            user = s.get(HippoUser, binding.user_id) if binding else None
            if binding and chat_type == "private":
                repo.touch_binding(s, binding, chat_id, frm.get("username"))
            family_id = user.family_id if user else None
            if chat_type == "group":
                group = repo.get_group(s, chat_id)
                family_id = group.family_id if group else family_id
            conv = chats.get_or_create_conversation(
                s, "telegram", chat_id, chat_type=chat_type,
                title=chat.get("title") or sender_name,
                user_id=user.id if (user and chat_type == "private") else None,
                family_id=family_id,
            )
            addressed, text = self._addressed(m, chat_type, text)
            row, is_new = chats.record_inbound(
                s, conv, external_id=f"{chat_id}:{m.get('message_id')}",
                sender_user_id=user.id if user else None,
                message_type=mtype, body=text or None,
            )
            if not is_new or not addressed:
                return
            if chat_type == "group" and user is None and not text.startswith("/start"):
                return  # strangers in a group: stay quiet

            self._typing(chat_id)
            media_path: Optional[Path] = None
            transcript: Optional[str] = None
            if mtype == "voice":
                if user is None:
                    return
                from app.services import ai_client
                try:
                    transcript = self._transcribe(voice)
                except ai_client.LocalUnavailable:
                    deliver_to_chat(s, "telegram", chat_id, Outbound(ai_client.LOCAL_UNAVAILABLE),
                                    chat_type=chat_type)
                    return
                if not transcript:
                    deliver_to_chat(s, "telegram", chat_id, Outbound(
                        "Sorry, I couldn't make out that voice message."),
                        chat_type=chat_type)
                    return
                text = transcript
                chats.update_inbound_text(s, row, transcript=transcript)
            elif mtype == "image":
                if user is None:
                    return
                media_path = self._save_photo(photo_id, photo_mime)
                if media_path is None:
                    deliver_to_chat(s, "telegram", chat_id, Outbound("I couldn't download that image."),
                                    chat_type=chat_type)
                    return
                chats.update_inbound_text(s, row, media_url=f"/api/media/{media_path.name}")

            inbound = Inbound(
                channel="telegram", chat_id=chat_id, sender_address=sender_id,
                user_id=user.id if user else None, text=text, message_type=mtype,
                chat_type=chat_type, sender_name=sender_name, sender_username=frm.get("username"),
                external_id=row.external_id, media_path=media_path, media_mime=photo_mime,
                conversation_id=conv.id,
            )
            replies = dispatch(s, inbound)
            for i, reply in enumerate(replies):
                if i == 0 and transcript:
                    reply = Outbound(f"🎙 \"{transcript}\"\n\n{reply.text}", reply.actions, reply.kind, reply.by)
                deliver_to_chat(s, "telegram", chat_id, reply, chat_type=chat_type,
                                user_id=inbound.user_id if chat_type == "private" else None,
                                family_id=family_id)

    def _handle_callback(self, cq: dict) -> None:
        from app.services.dispatch_service import dispatch
        from app.services.delivery_service import deliver_to_chat

        frm = cq.get("from") or {}
        msg = cq.get("message") or {}
        chat = msg.get("chat") or {}
        chat_id = str(chat.get("id", frm.get("id")))
        chat_type = "private" if chat.get("type", "private") == "private" else "group"
        try:
            self.api("answerCallbackQuery", callback_query_id=cq.get("id"))
        except Exception:
            pass

        parts = (cq.get("data") or "").split(":")
        if len(parts) != 3 or parts[0] != "a" or not parts[1].isdigit() or not parts[2].isdigit():
            return
        with new_session() as s:
            row = s.get(Message, int(parts[1]))
            actions = chats.message_actions(row)
            idx = int(parts[2])
            if idx >= len(actions):
                deliver_to_chat(s, "telegram", chat_id, Outbound("This button has expired."), chat_type=chat_type)
                return
            action = Action.from_dict(actions[idx])
            user = repo.get_user_by_binding(s, "telegram", str(frm.get("id")))
            # Mark the choice on the original message and drop the keyboard
            try:
                self.api("editMessageText", chat_id=chat_id, message_id=msg.get("message_id"),
                         text=f"{row.body}\n\n› {action.label}")
            except Exception:
                pass
            conv = chats.get_or_create_conversation(s, "telegram", chat_id, chat_type=chat_type)
            rec, is_new = chats.record_inbound(
                s, conv, external_id=f"cb:{cq.get('id')}", sender_user_id=user.id if user else None,
                message_type="action", body=action.label,
            )
            if not is_new:
                return
            inbound = Inbound(
                channel="telegram", chat_id=chat_id, sender_address=str(frm.get("id")),
                user_id=user.id if user else None, text=action.label, message_type="action",
                chat_type=chat_type, sender_name=frm.get("first_name"), sender_username=frm.get("username"),
                conversation_id=conv.id, action=action,
            )
            for reply in dispatch(s, inbound):
                deliver_to_chat(s, "telegram", chat_id, reply, chat_type=chat_type)

    # ── Media helpers ────────────────────────────────────────────────────────

    @staticmethod
    def _photo_ref(m: dict) -> tuple[Optional[str], Optional[str]]:
        if m.get("photo"):
            biggest = max(m["photo"], key=lambda p: p.get("file_size", 0) or p.get("width", 0))
            return biggest["file_id"], "image/jpeg"
        doc = m.get("document") or {}
        if (doc.get("mime_type") or "").startswith("image/"):
            return doc["file_id"], doc["mime_type"]
        return None, None

    def _save_photo(self, file_id: str, mime: Optional[str]) -> Optional[Path]:
        from app.services.media_service import get_media_path, save_uploaded_media
        try:
            raw = self.download_file(file_id)
        except Exception as exc:
            logger.warning("Photo download failed: %s", exc)
            return None
        url = save_uploaded_media(raw, mime or "image/jpeg")
        return get_media_path(url.rsplit("/", 1)[-1])

    def _transcribe(self, voice: dict) -> Optional[str]:
        from app.services import ai_client
        from app.services.stt_service import transcribe_audio_bytes
        try:
            raw = self.download_file(voice["file_id"])
            mime = voice.get("mime_type") or "audio/ogg"
            ext = "ogg" if "ogg" in mime else mime.rsplit("/", 1)[-1]
            _keep_voice_sample(raw, ext)
            return (transcribe_audio_bytes(raw, f"voice.{ext}", mime) or "").strip() or None
        except ai_client.LocalUnavailable:
            raise
        except Exception as exc:
            logger.warning("Voice transcription failed: %s", getattr(exc, "detail", exc))
            return None

    def _typing(self, chat_id: str) -> None:
        try:
            self.api("sendChatAction", chat_id=chat_id, action="typing", _timeout=5)
        except Exception:
            pass

    # ── Outbound ─────────────────────────────────────────────────────────────

    def send(self, chat_id: str, msg: Outbound, message_id: int) -> Optional[str]:
        text = msg.text or "…"
        chunks = [text[i:i + _MAX_TEXT] for i in range(0, len(text), _MAX_TEXT)]
        markup = None
        if msg.actions:
            buttons = [
                {"text": a.label[:64], "callback_data": f"a:{message_id}:{i}"}
                for i, a in enumerate(msg.actions)
            ]
            markup = {"inline_keyboard": [buttons[i:i + 3] for i in range(0, len(buttons), 3)]}
        sent_id = None
        try:
            for i, chunk in enumerate(chunks):
                res = self.api(
                    "sendMessage", chat_id=chat_id, text=chunk,
                    reply_markup=markup if i == len(chunks) - 1 else None,
                    disable_web_page_preview=True,
                )
                sent_id = str(res.get("message_id"))
        except TelegramError as exc:
            if exc.code in (400, 403):  # chat not found / bot blocked by the user
                raise ChannelUnavailable(exc.description) from exc
            raise
        return f"{chat_id}:{sent_id}" if sent_id else None
