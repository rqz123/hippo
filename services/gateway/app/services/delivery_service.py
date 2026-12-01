"""Outbound delivery: one place that knows how to reach a user or a chat.

Replaces the old per-call-site ``if whatsapp_mode == "bridge"`` branches.

- ``deliver_to_chat``   reply into the chat a message came from
- ``deliver_to_user``   push to every enabled binding of a user (Telegram + Earshot)
- ``deliver_to_family`` push to the family's Telegram group, else to every member
"""

import logging
from typing import Iterable, Optional

from sqlmodel import Session

from app.channels.base import Channel, ChannelUnavailable, Outbound
from app.models.account import HippoUser
from app.repositories import account_repository as repo
from app.repositories import chat_repository as chats

logger = logging.getLogger("hippo.delivery")

_channels: dict[str, Channel] = {}


def register_channel(channel: Channel) -> None:
    _channels[channel.name] = channel


def unregister_channel(name: str) -> None:
    _channels.pop(name, None)


def get_channel(name: str) -> Optional[Channel]:
    return _channels.get(name)


def channel_status() -> dict:
    return {name: ch.status() for name, ch in _channels.items()}


def deliver_to_chat(
    session: Session,
    channel: str,
    chat_id: str,
    msg: Outbound,
    *,
    chat_type: str = "private",
    user_id: Optional[str] = None,
    family_id: Optional[str] = None,
) -> bool:
    """Record ``msg`` in the conversation and send it. Returns True if delivered."""
    conv = chats.get_or_create_conversation(
        session, channel, chat_id, chat_type=chat_type, user_id=user_id, family_id=family_id
    )
    row = chats.record_outbound(
        session, conv, body=msg.text,
        actions=[a.to_dict() for a in msg.actions] or None, kind=msg.kind,
    )
    ch = _channels.get(channel)
    if ch is None:
        chats.mark_sent(session, row, None, "failed")
        logger.warning("No channel adapter registered for %s", channel)
        return False
    try:
        external_id = ch.send(str(chat_id), msg, row.id)
    except ChannelUnavailable as exc:
        chats.mark_sent(session, row, None, "undelivered")
        logger.info("%s unavailable for chat %s: %s", channel, chat_id, exc)
        return False
    except Exception as exc:
        chats.mark_sent(session, row, None, "failed")
        logger.error("Send via %s to %s failed: %s", channel, chat_id, exc)
        return False
    chats.mark_sent(session, row, external_id, "sent")
    return True


def deliver_to_user(
    session: Session,
    user_id: str,
    msg: Outbound,
    *,
    exclude: Iterable[str] = (),
) -> list[str]:
    """Push to all enabled bindings of a user. Returns the channels that delivered."""
    user = session.get(HippoUser, user_id)
    if user is None:
        logger.warning("Push to unknown user %s dropped", user_id)
        return []
    excluded = set(exclude)
    delivered: list[str] = []
    for b in repo.list_bindings(session, user_id):
        if not b.enabled or b.channel in excluded:
            continue
        if b.channel == "earshot":
            dev = repo.get_device(session, b.address)
            if dev is not None and not dev.speak_pushes:
                continue
        chat_type = "device" if b.channel == "earshot" else "private"
        if deliver_to_chat(
            session, b.channel, b.chat_id or b.address, msg,
            chat_type=chat_type, user_id=user_id, family_id=user.family_id,
        ):
            delivered.append(b.channel)
    if not delivered:
        logger.warning("Push to %s reached no channel", user_id)
    return delivered


def deliver_to_family(session: Session, family_id: str, msg: Outbound) -> list[str]:
    group = repo.get_family_group(session, family_id)
    if group is not None and deliver_to_chat(
        session, "telegram", group.chat_id, msg, chat_type="group", family_id=family_id
    ):
        return ["telegram:group"]
    delivered: list[str] = []
    for member in repo.get_family_members(session, family_id):
        delivered += deliver_to_user(session, member.id, msg)
    return delivered
