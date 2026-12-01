import hashlib
import secrets
import string
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlmodel import Session, select

from app.models.account import (
    HippoFamily,
    HippoUser,
    ChannelBinding,
    EarshotDevice,
    InviteToken,
    TelegramGroup,
)


def _new_id(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex}"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def has_any_user(session: Session) -> bool:
    return session.exec(select(HippoUser).limit(1)).first() is not None


# ── Users ──────────────────────────────────────────────────────────────────────

def get_user_by_id(session: Session, user_id: str) -> Optional[HippoUser]:
    return session.get(HippoUser, user_id)


def list_users(session: Session) -> list[HippoUser]:
    return list(session.exec(select(HippoUser).order_by(HippoUser.created_at)).all())


def count_admins(session: Session) -> int:
    return len(session.exec(select(HippoUser).where(HippoUser.role == "admin")).all())


def create_user(
    session: Session,
    display_name: Optional[str] = None,
    family_id: Optional[str] = None,
    role: str = "user",
    invited_by: Optional[str] = None,
) -> HippoUser:
    user = HippoUser(
        id=_new_id("usr_"),
        display_name=display_name,
        family_id=family_id,
        role=role,
        invited_by=invited_by,
        joined_at=_utc_now(),
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def update_user(session: Session, user: HippoUser, **kwargs) -> HippoUser:
    for k, v in kwargs.items():
        setattr(user, k, v)
    user.updated_at = _utc_now()
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def delete_user(session: Session, user: HippoUser) -> None:
    for b in list_bindings(session, user.id):
        session.delete(b)
    for d in session.exec(select(EarshotDevice).where(EarshotDevice.user_id == user.id)).all():
        session.delete(d)
    session.delete(user)
    session.commit()


def find_user(session: Session, ref: str) -> Optional[HippoUser]:
    """Resolve a user reference typed by an admin: @username, display name, or user id."""
    ref = ref.strip()
    if not ref:
        return None
    if ref.startswith("usr_"):
        return session.get(HippoUser, ref)
    if ref.startswith("@"):
        b = session.exec(
            select(ChannelBinding).where(
                ChannelBinding.channel == "telegram",
                ChannelBinding.username == ref[1:],
            )
        ).first()
        return session.get(HippoUser, b.user_id) if b else None
    lowered = ref.lower()
    for u in list_users(session):
        if (u.display_name or "").lower() == lowered:
            return u
    return None


# ── Channel bindings ───────────────────────────────────────────────────────────

def get_binding(session: Session, channel: str, address: str) -> Optional[ChannelBinding]:
    return session.exec(
        select(ChannelBinding).where(
            ChannelBinding.channel == channel,
            ChannelBinding.address == str(address),
        )
    ).first()


def get_user_by_binding(session: Session, channel: str, address: str) -> Optional[HippoUser]:
    b = get_binding(session, channel, address)
    return session.get(HippoUser, b.user_id) if b else None


def list_bindings(session: Session, user_id: str) -> list[ChannelBinding]:
    return list(session.exec(select(ChannelBinding).where(ChannelBinding.user_id == user_id)).all())


def bind_channel(
    session: Session,
    user_id: str,
    channel: str,
    address: str,
    chat_id: Optional[str] = None,
    username: Optional[str] = None,
) -> ChannelBinding:
    b = get_binding(session, channel, address)
    if b is None:
        b = ChannelBinding(user_id=user_id, channel=channel, address=str(address))
    b.user_id = user_id
    b.chat_id = str(chat_id) if chat_id is not None else (b.chat_id or str(address))
    if username is not None:
        b.username = username
    b.updated_at = _utc_now()
    session.add(b)
    session.commit()
    session.refresh(b)
    return b


def touch_binding(session: Session, b: ChannelBinding, chat_id: Optional[str], username: Optional[str]) -> None:
    changed = False
    if chat_id is not None and b.chat_id != str(chat_id):
        b.chat_id, changed = str(chat_id), True
    if username is not None and b.username != username:
        b.username, changed = username, True
    if changed:
        b.updated_at = _utc_now()
        session.add(b)
        session.commit()


def telegram_username(session: Session, user_id: str) -> Optional[str]:
    for b in list_bindings(session, user_id):
        if b.channel == "telegram" and b.username:
            return b.username
    return None


# ── Families ───────────────────────────────────────────────────────────────────

def get_family_by_id(session: Session, family_id: str) -> Optional[HippoFamily]:
    return session.get(HippoFamily, family_id)


def list_families(session: Session) -> list[HippoFamily]:
    return list(session.exec(select(HippoFamily).order_by(HippoFamily.created_at)).all())


def create_family(session: Session, name: str, created_by: Optional[str] = None) -> HippoFamily:
    family = HippoFamily(id=_new_id("fam_"), name=name, created_by=created_by)
    session.add(family)
    session.commit()
    session.refresh(family)
    return family


def update_family(session: Session, family: HippoFamily, **kwargs) -> HippoFamily:
    for k, v in kwargs.items():
        setattr(family, k, v)
    family.updated_at = _utc_now()
    session.add(family)
    session.commit()
    session.refresh(family)
    return family


def delete_family(session: Session, family: HippoFamily) -> None:
    for member in get_family_members(session, family.id):
        member.family_id = None
        member.updated_at = _utc_now()
        session.add(member)
    for g in session.exec(select(TelegramGroup).where(TelegramGroup.family_id == family.id)).all():
        session.delete(g)
    for t in session.exec(select(InviteToken).where(InviteToken.family_id == family.id)).all():
        session.delete(t)
    session.delete(family)
    session.commit()


def get_family_members(session: Session, family_id: str) -> list[HippoUser]:
    return list(session.exec(select(HippoUser).where(HippoUser.family_id == family_id)).all())


# ── Telegram groups ────────────────────────────────────────────────────────────

def get_group(session: Session, chat_id: str) -> Optional[TelegramGroup]:
    return session.get(TelegramGroup, str(chat_id))


def get_family_group(session: Session, family_id: str) -> Optional[TelegramGroup]:
    return session.exec(select(TelegramGroup).where(TelegramGroup.family_id == family_id)).first()


def bind_group(session: Session, chat_id: str, family_id: str, title: Optional[str], bound_by: str) -> TelegramGroup:
    g = session.get(TelegramGroup, str(chat_id)) or TelegramGroup(chat_id=str(chat_id), family_id=family_id)
    g.family_id, g.title, g.bound_by = family_id, title, bound_by
    session.add(g)
    session.commit()
    session.refresh(g)
    return g


def unbind_group(session: Session, chat_id: str) -> bool:
    g = session.get(TelegramGroup, str(chat_id))
    if g is None:
        return False
    session.delete(g)
    session.commit()
    return True


# ── Invite tokens ──────────────────────────────────────────────────────────────

def generate_token_id() -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "HIPPO-" + "".join(secrets.choice(alphabet) for _ in range(6))


def create_invite_token(
    session: Session,
    family_id: str,
    created_by: str,
    invitee_name: str,
    role: str = "user",
    weaving_hook_id: Optional[str] = None,
    token_id: Optional[str] = None,
) -> InviteToken:
    now = _utc_now()
    token = InviteToken(
        token_id=token_id or generate_token_id(),
        family_id=family_id,
        created_by=created_by,
        invitee_name=invitee_name,
        role=role,
        status="pending",
        weaving_hook_id=weaving_hook_id,
        created_at=now,
        expires_at=now + timedelta(days=7),
    )
    session.add(token)
    session.commit()
    session.refresh(token)
    return token


def get_invite_token(session: Session, token_id: str) -> Optional[InviteToken]:
    return session.get(InviteToken, token_id)


def list_invite_tokens(session: Session, family_id: Optional[str] = None) -> list[InviteToken]:
    q = select(InviteToken).order_by(InviteToken.created_at.desc())
    if family_id:
        q = q.where(InviteToken.family_id == family_id)
    return list(session.exec(q).all())


def count_pending_tokens(session: Session, family_id: str, created_by: str) -> int:
    now = _utc_now()
    rows = session.exec(
        select(InviteToken).where(
            InviteToken.family_id == family_id,
            InviteToken.created_by == created_by,
            InviteToken.status == "pending",
        )
    ).all()
    return sum(1 for r in rows if _aware(r.expires_at) > now)


def claim_invite_token(session: Session, token: InviteToken, used_by_user_id: str) -> bool:
    """pending → used. Returns True on success."""
    if token.status != "pending" or _aware(token.expires_at) < _utc_now():
        return False
    token.status = "used"
    token.used_at = _utc_now()
    token.used_by_user_id = used_by_user_id
    session.add(token)
    try:
        session.commit()
        return True
    except Exception:
        session.rollback()
        return False


# ── Earshot devices ────────────────────────────────────────────────────────────

def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def get_device(session: Session, device_id: str) -> Optional[EarshotDevice]:
    return session.get(EarshotDevice, device_id)


def list_devices(session: Session) -> list[EarshotDevice]:
    return list(session.exec(select(EarshotDevice).order_by(EarshotDevice.created_at)).all())


def pair_device(session: Session, device_id: str, user_id: str, label: Optional[str] = None) -> tuple[EarshotDevice, str]:
    """Create or re-key a device bound to user_id. Returns (device, plaintext key)."""
    key = "esk_" + secrets.token_urlsafe(24)
    dev = session.get(EarshotDevice, device_id) or EarshotDevice(
        device_id=device_id, api_key_hash="", user_id=user_id
    )
    dev.api_key_hash = hash_key(key)
    dev.user_id = user_id
    if label is not None:
        dev.label = label
    session.add(dev)
    session.commit()
    session.refresh(dev)
    bind_channel(session, user_id, "earshot", device_id, chat_id=device_id)
    return dev, key


def verify_device(session: Session, device_id: str, key: str) -> Optional[EarshotDevice]:
    dev = session.get(EarshotDevice, device_id)
    if dev is None or not key:
        return None
    if not secrets.compare_digest(dev.api_key_hash, hash_key(key)):
        return None
    return dev


def delete_device(session: Session, device_id: str) -> bool:
    dev = session.get(EarshotDevice, device_id)
    if dev is None:
        return False
    b = get_binding(session, "earshot", device_id)
    if b:
        session.delete(b)
    session.delete(dev)
    session.commit()
    return True
