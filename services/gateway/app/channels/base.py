"""Channel-neutral message types.

Every channel adapter (Telegram, Earshot, ...) converts its native events into an
``Inbound`` and hands it to ``dispatch_service.dispatch``; replies come back as a list
of ``Outbound`` which the adapter renders natively (Telegram text + inline buttons,
Earshot speech).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional, Protocol


@dataclass
class Action:
    """A button / quick reply.

    Either ``intent`` (+ ``entities``) is executed directly, or — when ``intent`` is
    None — ``text`` (default: ``label``) is treated as if the user had typed it.
    """
    label: str
    intent: Optional[str] = None
    entities: dict = field(default_factory=dict)
    text: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Action":
        return cls(
            label=str(d.get("label", "")),
            intent=d.get("intent"),
            entities=dict(d.get("entities") or {}),
            text=d.get("text"),
        )


@dataclass
class Outbound:
    text: str
    actions: list[Action] = field(default_factory=list)
    kind: str = "reply"          # reply | reminder | nudge | system
    by: str = "intent"           # intent | chat | command | action | system (for Earshot UI)


@dataclass
class Inbound:
    channel: str                 # telegram | earshot
    chat_id: str                 # conversation address on that channel
    sender_address: str          # Telegram user id / Earshot device id
    user_id: Optional[str]       # resolved Hippo user (None = unknown sender)
    text: Optional[str] = None
    message_type: str = "text"   # text | voice | image | action
    chat_type: str = "private"   # private | group | device
    sender_name: Optional[str] = None
    sender_username: Optional[str] = None
    external_id: Optional[str] = None
    media_path: Optional[Path] = None
    media_mime: Optional[str] = None
    conversation_id: Optional[int] = None
    action: Optional[Action] = None

    @property
    def source(self) -> str:
        """Value for the skills' ``source`` field."""
        return "voice" if self.channel == "earshot" else self.channel

    @property
    def session_key(self) -> str:
        """Key for per-user multi-turn state; group chats keep their own context."""
        if self.chat_type == "group":
            return f"{self.user_id}@{self.channel}:{self.chat_id}"
        return str(self.user_id)


class ChannelUnavailable(Exception):
    """The channel cannot deliver right now (offline device, bot not configured...)."""


class Channel(Protocol):
    name: str

    def send(self, chat_id: str, msg: Outbound, message_id: int) -> Optional[str]:
        """Deliver ``msg``; ``message_id`` is our DB id (used for button callbacks).

        Returns the channel's own message id. Raises ChannelUnavailable when it can't
        deliver right now.
        """
        ...

    def status(self) -> dict:
        ...
