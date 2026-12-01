import json
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, select

from app.models.account import HippoUser
from app.models.chat import Conversation, GatewayState, Message
from app.schemas.chat import ConversationRead, MessageRead


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ── Conversations ─────────────────────────────────────────────────────────────

def get_or_create_conversation(
    session: Session,
    channel: str,
    chat_id: str,
    chat_type: str = "private",
    title: str | None = None,
    user_id: str | None = None,
    family_id: str | None = None,
) -> Conversation:
    conv = session.exec(
        select(Conversation).where(Conversation.channel == channel, Conversation.chat_id == str(chat_id))
    ).first()
    if conv is None:
        conv = Conversation(
            channel=channel, chat_id=str(chat_id), chat_type=chat_type,
            title=title, user_id=user_id, family_id=family_id,
        )
        session.add(conv)
        session.commit()
        session.refresh(conv)
        return conv
    changed = False
    for attr, val in (("title", title), ("user_id", user_id), ("family_id", family_id)):
        if val is not None and getattr(conv, attr) != val:
            setattr(conv, attr, val)
            changed = True
    if changed:
        session.add(conv)
        session.commit()
        session.refresh(conv)
    return conv


def get_conversation_or_404(session: Session, conversation_id: int) -> Conversation:
    conversation = session.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    return conversation


def list_conversations(session: Session) -> list[ConversationRead]:
    items: list[ConversationRead] = []
    for conv in session.exec(select(Conversation).order_by(Conversation.updated_at.desc())).all():
        latest = session.exec(
            select(Message).where(Message.conversation_id == conv.id).order_by(Message.created_at.desc())
        ).first()
        preview = None
        if latest:
            if latest.message_type == "image":
                preview = latest.body or "📷 Image"
            elif latest.message_type == "voice":
                preview = latest.transcript or "🎙 Voice"
            else:
                preview = latest.body
        user_name = None
        if conv.user_id:
            u = session.get(HippoUser, conv.user_id)
            user_name = u.display_name if u else None
        items.append(ConversationRead(
            id=conv.id, channel=conv.channel, chat_id=conv.chat_id, chat_type=conv.chat_type,
            title=conv.title or user_name or conv.chat_id, user_id=conv.user_id,
            family_id=conv.family_id, updated_at=conv.updated_at,
            latest_message=preview, latest_message_type=latest.message_type if latest else None,
            unread_count=conv.unread_count,
        ))
    return items


def list_conversation_messages(session: Session, conversation_id: int) -> list[MessageRead]:
    messages = session.exec(
        select(Message).where(Message.conversation_id == conversation_id).order_by(Message.created_at.asc())
    ).all()
    return [MessageRead.model_validate(m) for m in messages]


def recent_messages(session: Session, conversation_id: int, limit: int = 10) -> list[Message]:
    rows = session.exec(
        select(Message).where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.desc()).limit(limit)
    ).all()
    return list(reversed(rows))


def mark_conversation_read(session: Session, conversation_id: int) -> None:
    conversation = session.get(Conversation, conversation_id)
    if conversation and conversation.unread_count > 0:
        conversation.unread_count = 0
        session.add(conversation)
        session.commit()


# ── Messages ──────────────────────────────────────────────────────────────────

def record_inbound(
    session: Session,
    conv: Conversation,
    *,
    external_id: str | None,
    sender_user_id: str | None,
    message_type: str,
    body: str | None,
    media_url: str | None = None,
    transcript: str | None = None,
) -> tuple[Message, bool]:
    """Store an inbound message. Returns (message, is_new); duplicates are not re-dispatched."""
    if external_id:
        existing = session.exec(
            select(Message).where(Message.channel == conv.channel, Message.external_id == external_id)
        ).first()
        if existing is not None:
            return existing, False
    msg = Message(
        conversation_id=conv.id, channel=conv.channel, external_id=external_id,
        sender_user_id=sender_user_id, direction="inbound", message_type=message_type,
        body=body, media_url=media_url, transcript=transcript, delivery_status="delivered",
    )
    session.add(msg)
    conv.updated_at = _now()
    conv.unread_count = (conv.unread_count or 0) + 1
    session.add(conv)
    try:
        session.commit()
    except IntegrityError:  # concurrent duplicate
        session.rollback()
        existing = session.exec(
            select(Message).where(Message.channel == conv.channel, Message.external_id == external_id)
        ).first()
        return existing, False
    session.refresh(msg)
    return msg, True


def update_inbound_text(session: Session, msg: Message, transcript: str | None = None, media_url: str | None = None) -> None:
    if transcript is not None:
        msg.transcript = transcript
    if media_url is not None:
        msg.media_url = media_url
    session.add(msg)
    session.commit()


def record_outbound(
    session: Session,
    conv: Conversation,
    *,
    body: str,
    actions: list[dict] | None = None,
    kind: str = "reply",
    message_type: str = "text",
) -> Message:
    msg = Message(
        conversation_id=conv.id, channel=conv.channel, direction="outbound",
        message_type=message_type, body=body,
        actions=json.dumps(actions, ensure_ascii=False) if actions else None,
        kind=kind, delivery_status="queued",
    )
    session.add(msg)
    conv.updated_at = _now()
    session.add(conv)
    session.commit()
    session.refresh(msg)
    return msg


def mark_sent(session: Session, msg: Message, external_id: str | None, status_: str = "sent") -> None:
    msg.external_id = external_id
    msg.delivery_status = status_
    session.add(msg)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()


def message_actions(msg: Message | None) -> list[dict]:
    if msg is None or not msg.actions:
        return []
    try:
        return json.loads(msg.actions)
    except Exception:
        return []


def count_family_inbound(session: Session, user_ids: list[str], since: datetime) -> int:
    if not user_ids:
        return 0
    return session.exec(
        select(func.count(Message.id)).where(
            Message.sender_user_id.in_(user_ids),
            Message.direction == "inbound",
            Message.created_at >= since,
        )
    ).one() or 0


def clear_conversation_messages(session: Session, conversation: Conversation) -> None:
    for m in session.exec(select(Message).where(Message.conversation_id == conversation.id)).all():
        session.delete(m)
    conversation.updated_at = _now()
    session.add(conversation)
    session.commit()


def delete_conversation(session: Session, conversation: Conversation) -> None:
    clear_conversation_messages(session, conversation)
    session.delete(conversation)
    session.commit()


def delete_all_conversations(session: Session) -> None:
    for m in session.exec(select(Message)).all():
        session.delete(m)
    for c in session.exec(select(Conversation)).all():
        session.delete(c)
    session.commit()


# ── Key/value state ───────────────────────────────────────────────────────────

def get_state(session: Session, key: str, default: str | None = None) -> str | None:
    row = session.get(GatewayState, key)
    return row.value if row else default


def set_state(session: Session, key: str, value: str) -> None:
    row = session.get(GatewayState, key) or GatewayState(key=key, value=value)
    row.value = value
    session.add(row)
    session.commit()


def window_start(minutes: int) -> datetime:
    return _now() - timedelta(minutes=minutes)
