"""Conversation log, channel-agnostic.

A Conversation is one chat on one channel (a Telegram private chat, a Telegram group,
an Earshot device). Messages record who sent them (``sender_user_id``) so family
traffic can be counted without phone numbers.
"""

from datetime import datetime, timezone

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Conversation(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("channel", "chat_id", name="uq_conversation_chat"),)

    id: int | None = Field(default=None, primary_key=True)
    channel: str = Field(index=True)            # telegram | earshot
    chat_id: str
    chat_type: str = "private"                  # private | group | device
    title: str | None = None
    user_id: str | None = Field(default=None, index=True)   # owner for private chats/devices
    family_id: str | None = Field(default=None, index=True)
    unread_count: int = Field(default=0)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class Message(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("channel", "external_id", name="uq_message_external"),)

    id: int | None = Field(default=None, primary_key=True)
    conversation_id: int = Field(index=True, foreign_key="conversation.id")
    channel: str
    external_id: str | None = Field(default=None, index=True)
    sender_user_id: str | None = Field(default=None, index=True)
    direction: str                               # inbound | outbound
    message_type: str                            # text | voice | image | action | command
    body: str | None = None
    media_url: str | None = None
    transcript: str | None = None
    actions: str | None = None                   # JSON list of Action dicts (buttons)
    kind: str | None = None                      # reply | reminder | nudge | system
    delivery_status: str = "pending"
    created_at: datetime = Field(default_factory=utc_now, index=True)


class GatewayState(SQLModel, table=True):
    """Small persistent key/value store (e.g. Telegram getUpdates offset)."""
    __tablename__ = "gateway_state"

    key: str = Field(primary_key=True)
    value: str
