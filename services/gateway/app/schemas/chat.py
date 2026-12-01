from datetime import datetime

from pydantic import BaseModel, ConfigDict


class ConversationRead(BaseModel):
    id: int
    channel: str
    chat_id: str
    chat_type: str
    title: str
    user_id: str | None = None
    family_id: str | None = None
    updated_at: datetime
    latest_message: str | None
    latest_message_type: str | None
    unread_count: int = 0


class MessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    conversation_id: int
    channel: str
    external_id: str | None
    sender_user_id: str | None
    direction: str
    message_type: str
    body: str | None
    media_url: str | None
    transcript: str | None
    kind: str | None = None
    delivery_status: str
    created_at: datetime
