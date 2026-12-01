"""Earshot device API.

POST /api/channels/earshot/ask   (header X-Earshot-Key)
    {"device_id", "text", "lang"?, "reply_to"?}  →  {"reply", "by", "actions"}
    ``reply_to`` = id of a pushed ``say`` frame; a short spoken answer ("知道了",
    "稍后提醒") is then mapped onto that reminder's buttons.

WS  /api/channels/earshot/ws?device_id=...   (header X-Earshot-Key, or ?key=)
    server → device: {"type":"hello"}, {"type":"say", id, text, display, kind, actions},
                     {"type":"settings", answer_ai, at}   (the shared Local/Cloud AI switch)
    device → server: {"type":"ping"}, {"type":"status", id, status: "spoken"|"shown"},
                     {"type":"state", hippo, mode, state, accepting_pushes, answer_ai, answer_ai_at, ...}
"""

import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel
from sqlmodel import Session

from app.channels.base import Inbound
from app.channels.earshot import match_spoken_action, speakable
from app.db.session import get_session, new_session
from app.models.account import HippoUser, EarshotDevice
from app.models.chat import Message
from app.repositories import account_repository as repo
from app.repositories import chat_repository as chats
from app.services import delivery_service

logger = logging.getLogger("hippo.earshot.api")
earshot_router = APIRouter(prefix="/api/channels/earshot", tags=["earshot"])


class AskRequest(BaseModel):
    device_id: str
    text: str
    lang: Optional[str] = None
    reply_to: Optional[int] = None


class AskResponse(BaseModel):
    reply: str
    speak: str
    by: str
    actions: list[str] = []


def _auth(session: Session, device_id: str, key: Optional[str]) -> EarshotDevice:
    dev = repo.verify_device(session, device_id, key or "")
    if dev is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unknown device or bad key")
    dev.last_seen = datetime.now(timezone.utc)
    session.add(dev)
    session.commit()
    return dev


@earshot_router.post("/ask", response_model=AskResponse)
def ask(
    body: AskRequest,
    x_earshot_key: Optional[str] = Header(default=None),
    session: Session = Depends(get_session),
) -> AskResponse:
    from app.services.dispatch_service import dispatch

    dev = _auth(session, body.device_id, x_earshot_key)
    user = session.get(HippoUser, dev.user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Device owner no longer exists")
    text = body.text.strip()
    if not text:
        return AskResponse(reply="", speak="", by="none")

    action = None
    if body.reply_to:
        pushed = session.get(Message, body.reply_to)
        if pushed is not None and pushed.channel == "earshot" and pushed.direction == "outbound":
            action = match_spoken_action(text, chats.message_actions(pushed))

    conv = chats.get_or_create_conversation(
        session, "earshot", dev.device_id, chat_type="device",
        title=dev.label or "Earshot", user_id=user.id, family_id=user.family_id,
    )
    chats.record_inbound(
        session, conv, external_id=None, sender_user_id=user.id,
        message_type="action" if action else "voice", body=None, transcript=text,
    )
    inbound = Inbound(
        channel="earshot", chat_id=dev.device_id, sender_address=dev.device_id, user_id=user.id,
        text=text, message_type="text", chat_type="device", sender_name=user.display_name,
        conversation_id=conv.id, action=action,
    )
    replies = dispatch(session, inbound)
    for r in replies:
        row = chats.record_outbound(session, conv, body=r.text, kind=r.kind,
                                    actions=[a.to_dict() for a in r.actions] or None)
        chats.mark_sent(session, row, None, "answered")
    reply = "\n".join(r.text for r in replies if r.text)
    return AskResponse(
        reply=reply,
        speak=speakable(reply),
        by=replies[0].by if replies else "none",
        actions=[a.label for r in replies for a in r.actions],
    )


@earshot_router.websocket("/ws")
async def push_socket(websocket: WebSocket, device_id: str, key: Optional[str] = None):
    key = key or websocket.headers.get("x-earshot-key")
    with new_session() as s:
        try:
            dev = _auth(s, device_id, key)
        except HTTPException:
            await websocket.close(code=4401)
            return
        user = s.get(HippoUser, dev.user_id)
        user_name = user.display_name if user else None

    channel = delivery_service.get_channel("earshot")
    if channel is None:
        await websocket.close(code=4503)
        return
    await websocket.accept()
    channel.attach(device_id, websocket, asyncio.get_running_loop())
    try:
        await websocket.send_json({"type": "hello", "device_id": device_id, "user": user_name})
        while True:
            frame = await websocket.receive_json()
            kind = frame.get("type")
            if kind == "ping":
                await websocket.send_json({"type": "pong"})
            elif kind == "state":
                channel.update_state(device_id, frame)
                reply = await asyncio.to_thread(_sync_ai, device_id, frame)
                if reply:
                    await websocket.send_json(reply)
            elif kind == "status" and isinstance(frame.get("id"), int):
                await asyncio.to_thread(_mark_status, frame["id"], str(frame.get("status", "spoken"))[:20])
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.info("Earshot socket %s closed: %s", device_id, exc)
    finally:
        channel.detach(device_id, websocket)


def _sync_ai(device_id: str, state: dict) -> Optional[dict]:
    from app.services import ai_settings
    with new_session() as s:
        return ai_settings.sync_from_device(s, device_id, state)


def _mark_status(message_id: int, status_: str) -> None:
    with new_session() as s:
        row = s.get(Message, message_id)
        if row is not None and row.channel == "earshot":
            row.delivery_status = status_
            s.add(row)
            s.commit()
