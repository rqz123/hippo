"""Hippo identity model.

A person is an ``HippoUser`` (internal id ``usr_<hex>``). How we reach them is a
``ChannelBinding``: one row per channel address (a Telegram user id, an Earshot
device id, ...). No phone numbers anywhere.
"""

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class HippoFamily(SQLModel, table=True):
    __tablename__ = "hippo_families"

    id: str = Field(primary_key=True)           # fam_<uuid.hex>
    name: str
    created_by: Optional[str] = Field(default=None)  # usr_<uuid.hex>, no FK to avoid circular ref
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)


class HippoUser(SQLModel, table=True):
    __tablename__ = "hippo_users"

    id: str = Field(primary_key=True)           # usr_<uuid.hex>
    display_name: Optional[str] = None
    role: str = Field(default="user")            # "user" | "admin"
    family_id: Optional[str] = Field(default=None, index=True, foreign_key="hippo_families.id")
    invited_by: Optional[str] = Field(default=None)   # user_id of the admin who invited
    joined_at: Optional[datetime] = Field(default=None)
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)


class ChannelBinding(SQLModel, table=True):
    """How to reach a user on one channel.

    telegram: address = Telegram user id, chat_id = private chat id (same number)
    earshot:  address = device id,        chat_id = device id
    """
    __tablename__ = "channel_bindings"
    __table_args__ = (UniqueConstraint("channel", "address", name="uq_channel_address"),)

    id: int | None = Field(default=None, primary_key=True)
    user_id: str = Field(index=True, foreign_key="hippo_users.id")
    channel: str = Field(index=True)
    address: str
    chat_id: Optional[str] = None
    username: Optional[str] = None               # Telegram @username (without @)
    enabled: bool = True                         # receives pushes
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)


class TelegramGroup(SQLModel, table=True):
    """A Telegram group chat bound to a family (family-wide pushes go here)."""
    __tablename__ = "telegram_groups"

    chat_id: str = Field(primary_key=True)
    family_id: str = Field(index=True, foreign_key="hippo_families.id")
    title: Optional[str] = None
    bound_by: Optional[str] = None
    created_at: datetime = Field(default_factory=_utc_now)


class EarshotDevice(SQLModel, table=True):
    """A local Earshot voice device; speaks as (and for) one Hippo user."""
    __tablename__ = "earshot_devices"

    device_id: str = Field(primary_key=True)
    api_key_hash: str
    user_id: str = Field(index=True, foreign_key="hippo_users.id")
    label: Optional[str] = None
    speak_pushes: bool = True
    last_seen: Optional[datetime] = None
    created_at: datetime = Field(default_factory=_utc_now)


class InviteToken(SQLModel, table=True):
    __tablename__ = "invite_tokens"

    token_id: str = Field(primary_key=True)     # HIPPO-{6 chars}; Telegram deep-link start param
    family_id: str = Field(foreign_key="hippo_families.id")
    created_by: str                              # admin user_id, or "system" for bootstrap
    invitee_name: str                            # name set by admin
    role: str = Field(default="user")            # role granted on activation
    status: str = Field(default="pending")      # pending | used | expired
    weaving_hook_id: Optional[str] = Field(default=None)
    shadow_entity_id: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=_utc_now)
    expires_at: datetime                         # created_at + 7 days
    used_at: Optional[datetime] = Field(default=None)
    used_by_user_id: Optional[str] = Field(default=None)
