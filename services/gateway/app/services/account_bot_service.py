"""
Bot commands (Telegram; plain text from any channel).

Everyone:
  /start [token]        join via an invite deep link (t.me/<bot>?start=HIPPO-XXXXXX)
  /help
  /threads [n]  /thread get|delete|links #id  /note ...  /find <q>  /link #a #b  /unlink #a #b
  /earshot [device]     pair the local Earshot voice device with your account (private chat)
  /cancel

Admins:
  /invite <name>  or  邀请 <name>     invite link for a new family member
  /users  /families  /status
  /setrole <@user|name> admin|user
  /remove <@user|name>                (asks for Y confirmation)
  /bindfamily  /unbindfamily          (in a Telegram group: family pushes go to the group)

Called by dispatch_service before intent detection. Returns a reply (str or Outbound)
if the message was handled, else None.
"""

import logging
import os
import re
import socket
import threading
from datetime import datetime, timezone
from typing import Optional, Union

import httpx
from sqlmodel import Session

import app.repositories.account_repository as repo
from app.core.config import get_settings
from app.channels.base import Action, Inbound, Outbound
from app.models.account import HippoUser

logger = logging.getLogger("hippo.bot")

# user_id → {"action": str, ...}
_pending_confirmations: dict[str, dict] = {}

_INVITE_PATTERN = re.compile(r'^(?:邀请|invite)\s+(.+)$', re.IGNORECASE)
_TOKEN_PATTERN = re.compile(r'^HIPPO-[A-Z0-9]{6}$')
_MAX_PENDING_TOKENS = 5

Reply = Optional[Union[str, Outbound]]

HELP_USER = """\
🤵 Hippo — what I can do

• Schedule: "lunch with Anna tomorrow at 12pm" (reminded 30 min before) · "remind me at 9pm to call mom"
• Notes/Threads: "note: dentist on Tuesday" · "note: wifi password is …"
• Expenses: "spent $35 on lunch" · send a photo of a receipt 📷
• Voice: send a voice message 🎙
• Anything else: just ask. Chinese works as well as English.

Schedule: /today · /tomorrow · /week · /upcoming — or ask "what's on Friday?"
Money: /spent
Notes: /threads · /find <word> · /thread get #id
Other: /earshot · /cancel"""

HELP_ADMIN = """

Admin: /invite <name> · /users · /families · /status · /setrole @user admin|user · /remove @user
Group: /bindfamily (family reminders go to this group)"""


# ── Helpers ─────────────────────────────────────────────────────────────────────

def bot_username() -> Optional[str]:
    from app.services.delivery_service import get_channel
    ch = get_channel("telegram")
    return getattr(ch, "username", None) if ch else None


def invite_link(token_id: str) -> str:
    username = bot_username()
    if not username:
        return f"(Telegram bot not configured — token: {token_id})"
    return f"https://t.me/{username}?start={token_id}"


def _split_command(text: str) -> tuple[str, str]:
    """'/invite@hippo_bot Bob' → ('/invite', 'Bob'). Lower-cases the command."""
    parts = text.strip().split(None, 1)
    cmd = parts[0].split("@", 1)[0].lower()
    return cmd, (parts[1].strip() if len(parts) > 1 else "")


def _init_persona(user_id: str, family_id: str, display_name: str | None = None) -> None:
    """Fire-and-forget: initialize PersonaProfile in Brain when a user joins a family."""
    def _post():
        from app.core.config import get_settings
        settings = get_settings()
        if not settings.brain_url or not settings.hippo_internal_key:
            return
        try:
            httpx.post(
                f"{settings.brain_url}/api/brain/personas",
                json={"user_id": user_id, "family_id": family_id, "display_name": display_name},
                headers={"X-Hippo-API-Key": settings.hippo_internal_key},
                timeout=5.0,
            )
        except Exception:
            pass

    threading.Thread(target=_post, daemon=True).start()


def _name(session: Session, u: HippoUser) -> str:
    tg = repo.telegram_username(session, u.id)
    base = u.display_name or u.id[:12]
    return f"{base} (@{tg})" if tg else base


# ── Entry point ─────────────────────────────────────────────────────────────────

def handle_bot_command(session: Session, inbound: Inbound, user: Optional[HippoUser]) -> Reply:
    text = (inbound.text or "").strip()

    # Pending confirmation (Y/YES) — a new command cancels it.
    if user and user.id in _pending_confirmations:
        if text.startswith("/") or _INVITE_PATTERN.match(text):
            _pending_confirmations.pop(user.id)
        else:
            return _handle_confirmation(session, user, text)

    invite_match = _INVITE_PATTERN.match(text)
    if invite_match and user and user.role == "admin":
        return _cmd_invite(session, user, invite_match.group(1).strip())

    if not text.startswith("/"):
        return None

    cmd, arg = _split_command(text)

    if cmd == "/start":
        return _cmd_start(session, inbound, user, arg)

    if user is None:
        return None  # dispatch replies "not registered"

    if cmd == "/help":
        return HELP_USER + (HELP_ADMIN if user.role == "admin" else "")
    if cmd == "/cancel":
        from app.services.pending_sessions import clear
        clear(inbound.session_key)
        return "OK, cancelled."
    if cmd == "/earshot":
        return _cmd_earshot(session, inbound, user, arg)

    thread_reply = _dispatch_thread_command(session, inbound, user, cmd, arg)
    if thread_reply is not None:
        return thread_reply

    admin_cmds = {
        "/invite": lambda: _cmd_invite(session, user, arg),
        "/users": lambda: _cmd_users(session),
        "/families": lambda: _cmd_families(session),
        "/status": lambda: _cmd_status(session),
        "/setrole": lambda: _cmd_setrole(session, user, arg),
        "/remove": lambda: _cmd_remove(session, user, arg),
        "/bindfamily": lambda: _cmd_bindfamily(session, inbound, user),
        "/unbindfamily": lambda: _cmd_unbindfamily(session, inbound),
    }
    if cmd in admin_cmds:
        if user.role != "admin":
            return "❌ Admin only."
        return admin_cmds[cmd]()

    return f"Unknown command {cmd}. Send /help to see what I can do."


# ── /start and invites ──────────────────────────────────────────────────────────

def _cmd_start(session: Session, inbound: Inbound, user: Optional[HippoUser], arg: str) -> Reply:
    token = arg.strip().upper()
    if token and _TOKEN_PATTERN.match(token):
        if inbound.chat_type != "private":
            return "Please open the invite link in a private chat with me."
        return activate_invite(session, inbound, token)
    if user is not None:
        fam = repo.get_family_by_id(session, user.family_id) if user.family_id else None
        hello = f"Welcome back, {user.display_name or 'friend'}!"
        if fam:
            hello += f" ({fam.name})"
        return hello + "\n\n" + HELP_USER
    if not repo.has_any_user(session):
        return ("Hippo isn't set up yet. Open the Hippo web admin, create your family and "
                "use the admin invite link it gives you.")
    from app.services.dispatch_service import NOT_REGISTERED
    return NOT_REGISTERED


def activate_invite(session: Session, inbound: Inbound, token_id: str) -> Reply:
    """Bind the Telegram sender to a new Hippo user from an invite token."""
    token = repo.get_invite_token(session, token_id)
    if token is None:
        return "This invite code doesn't exist. Please ask the admin for a new one."
    if token.status == "used":
        return ("This invite link has already been used. If it was you, just talk to me 😊 "
                "Otherwise ask the admin for a new invite.")
    if token.status == "expired" or repo._aware(token.expires_at) < datetime.now(timezone.utc):
        if token.status != "expired":
            token.status = "expired"
            session.add(token)
            session.commit()
        return "This invite link has expired. Please ask the admin for a new one."

    existing = repo.get_user_by_binding(session, inbound.channel, inbound.sender_address)
    if existing is not None:
        return "You're already set up. Talk to me anytime 😊"

    family = repo.get_family_by_id(session, token.family_id)
    if family is None:
        return "This invite's family no longer exists. Please ask the admin for a new invite."

    display_name = token.invitee_name or inbound.sender_name or "Friend"
    inviter_id = token.created_by if token.created_by != "system" else None
    if not repo.claim_invite_token(session, token, used_by_user_id="(claiming)"):
        return "This invite link was just used by someone else. Please ask the admin for a new one."

    user = repo.create_user(session, display_name=display_name, family_id=family.id,
                            role=token.role or "user", invited_by=inviter_id)
    token.used_by_user_id = user.id
    session.add(token)
    session.commit()
    repo.bind_channel(session, user.id, inbound.channel, inbound.sender_address,
                      chat_id=inbound.chat_id, username=inbound.sender_username)
    inbound.user_id = user.id

    _init_persona(user.id, family.id, display_name=display_name)

    if user.role == "admin":
        return (f"✅ Welcome {display_name}! You are the admin of \"{family.name}\".\n\n"
                + HELP_USER + HELP_ADMIN)

    inviter = repo.get_user_by_id(session, inviter_id) if inviter_id else None
    admin_name = (inviter.display_name if inviter else None) or "Admin"
    threading.Thread(target=_run_onboarding_async,
                     args=(user.id, display_name, admin_name, token.weaving_hook_id),
                     daemon=True).start()
    if inviter:
        threading.Thread(target=_notify_user_async,
                         args=(inviter.id, f"✅ {display_name} accepted your invite and joined {family.name}."),
                         daemon=True).start()
    return f"✅ Welcome to \"{family.name}\", {display_name}!"


def _run_onboarding_async(user_id: str, user_name: str, admin_name: str, weaving_hook_id: str | None) -> None:
    try:
        from app.services.onboarding_service import run_onboarding
        run_onboarding(user_id=user_id, user_name=user_name, admin_name=admin_name,
                       weaving_hook_id=weaving_hook_id)
    except Exception as exc:
        logger.warning("Onboarding failed for %s: %s", user_id, exc)


def _notify_user_async(user_id: str, text: str) -> None:
    try:
        from app.db.session import new_session
        from app.services.delivery_service import deliver_to_user
        with new_session() as s:
            deliver_to_user(s, user_id, Outbound(text, kind="system", by="system"), exclude=("earshot",))
    except Exception as exc:
        logger.warning("Notify %s failed: %s", user_id, exc)


def create_invite(session: Session, family_id: str, created_by: str, invitee_name: str, role: str = "user") -> tuple[str, str]:
    """Create an invite token; returns (token_id, deep link)."""
    token = repo.create_invite_token(session, family_id=family_id, created_by=created_by,
                                     invitee_name=invitee_name, role=role)
    return token.token_id, invite_link(token.token_id)


def _cmd_invite(session: Session, admin: HippoUser, invitee_name: str) -> str:
    if not admin.family_id:
        return "❌ You need to be in a family to invite others."
    if not invitee_name.strip():
        return "Usage: /invite <name>"
    if repo.count_pending_tokens(session, admin.family_id, admin.id) >= _MAX_PENDING_TOKENS:
        return f"❌ You already have {_MAX_PENDING_TOKENS} pending invites. Wait for them to be used or expire."
    family = repo.get_family_by_id(session, admin.family_id)
    token_id, link = create_invite(session, admin.family_id, admin.id, invitee_name.strip())
    token = repo.get_invite_token(session, token_id)
    until = repo._aware(token.expires_at).strftime("%Y-%m-%d")
    return (
        f"🛡️ Hippo family invite\n\n"
        f"{admin.display_name or 'Admin'} invites {invitee_name} to join \"{family.name if family else ''}\".\n\n"
        f"👉 {link}\n\n"
        f"Forward this link to {invitee_name} and open it in Telegram to join "
        f"(one use, valid until {until})."
    )


# ── Earshot pairing ─────────────────────────────────────────────────────────────

def _cmd_earshot(session: Session, inbound: Inbound, user: HippoUser, arg: str) -> str:
    if inbound.chat_type != "private":
        return "Send /earshot in a private chat with me (the reply contains a device key)."
    device_id = re.sub(r"[^A-Za-z0-9_.-]", "", arg) or f"earshot-{socket.gethostname()}"
    dev, key = repo.pair_device(session, device_id, user.id, label="Earshot")
    gateway_url = os.environ.get("HIPPO_PUBLIC_URL", "http://127.0.0.1:8000")
    return (
        f"🎙 Earshot paired with your account ({dev.device_id}).\n\n"
        f"Put these lines in ~/.config/earshot/.env on the device, then restart Earshot:\n\n"
        f"HIPPO_URL={gateway_url}\n"
        f"HIPPO_DEVICE_ID={dev.device_id}\n"
        f"HIPPO_DEVICE_KEY={key}\n"
        + (f"HIPPO_LLM_KEY={get_settings().earshot_llm_key}\n" if get_settings().earshot_llm_key else "")
        + "\nThen turn on \"Connect to Hippo\" in Earshot's Settings. "
        f"Running /earshot again issues a new key (the old one stops working)."
    )


# ── Thread commands (all registered users) ──────────────────────────────────────

def _thread(session: Session, inbound: Inbound, user: HippoUser, intent: str, entities: dict) -> str:
    from app.services.dispatch_service import build_payload, call_service, get_registry
    service = get_registry().find_service(intent)
    if service is None:
        return "Thread service not configured."
    resp = call_service(service, build_payload(user, intent, entities, inbound.source, inbound.conversation_id),
                        timeout=12.0)
    if resp is None:
        return "⚠️ Thread service error. Please try again."
    return resp.get("message", "") or "Done."


_SCHEDULE_CMDS = {"/today": "today", "/tomorrow": "tomorrow", "/week": "week"}


def schedule_actions(current: Optional[str]) -> list[Action]:
    """Buttons under a schedule: the other days."""
    days = [("Today", "today"), ("Tomorrow", "tomorrow"), ("This week", "week")]
    return [Action(label=label, intent="get_schedule", entities={"date": d})
            for label, d in days if d != (current or "today")]


def _dispatch_thread_command(session: Session, inbound: Inbound, user: HippoUser, cmd: str, arg: str) -> Reply:
    if cmd in _SCHEDULE_CMDS:
        when = _SCHEDULE_CMDS[cmd]
        text = _thread(session, inbound, user, "get_schedule", {"date": when})
        return Outbound(text, actions=schedule_actions(when), by="command")
    if cmd == "/upcoming":
        return _thread(session, inbound, user, "list_reminders", {})
    if cmd == "/spent":
        from app.services.dispatch_service import build_payload, call_service, get_registry
        service = get_registry().find_service("spending_summary")
        if service is None:
            return "OurCents is not available right now."
        resp = call_service(service, build_payload(user, "spending_summary", {}, inbound.source,
                                                   inbound.conversation_id), timeout=12.0)
        return (resp or {}).get("message") or "⚠️ OurCents error. Please try again."
    if cmd == "/note":
        cmd = "/thread"
    if cmd == "/threads":
        m = re.match(r"(\d+)", arg)
        return _thread(session, inbound, user, "list_threads", {"limit": int(m.group(1)) if m else 5})
    if cmd == "/find":
        if not arg:
            return "Usage: /find <search term>"
        return _thread(session, inbound, user, "search_threads", {"query": arg})
    if cmd in ("/link", "/unlink"):
        ids = re.findall(r"#?(\d+)", arg)
        if len(ids) < 2:
            return f"Usage: {cmd} #<id_A> #<id_B>"
        intent = "thread_link" if cmd == "/link" else "thread_unlink"
        return _thread(session, inbound, user, intent, {"thread_a": int(ids[0]), "thread_b": int(ids[1])})
    if cmd != "/thread":
        return None

    sub, _, rest = arg.partition(" ")
    sub = sub.lower()
    m = re.search(r"#?(\d+)", rest)
    if sub == "list":
        return _thread(session, inbound, user, "list_threads", {"limit": int(m.group(1)) if m else 5})
    if sub == "get":
        if not m:
            return "Usage: /thread get #<id>"
        return _thread(session, inbound, user, "thread_get", {"short_id": int(m.group(1))})
    if sub == "links":
        return _thread(session, inbound, user, "thread_links", {"short_id": int(m.group(1)) if m else None})
    if sub == "delete":
        if not m:
            return "Usage: /thread delete #<id>"
        short_id = int(m.group(1))
        _pending_confirmations[user.id] = {"action": "thread_delete", "short_id": short_id,
                                           "inbound": inbound}
        return f"⚠️ Delete Thread #{short_id}? Reply Y to confirm."
    return "Usage: /thread list | get #id | delete #id | links #id"


# ── Confirmation ────────────────────────────────────────────────────────────────

def _handle_confirmation(session: Session, user: HippoUser, text: str) -> str:
    pending = _pending_confirmations.pop(user.id)
    if text.strip().upper() not in ("YES", "Y", "是", "确认"):
        return "Cancelled."
    if pending["action"] == "remove_user":
        target = repo.get_user_by_id(session, pending["target"])
        if not target:
            return "⚠️ User not found."
        if target.role == "admin" and repo.count_admins(session) <= 1:
            return "❌ Cannot remove the last admin."
        name = target.display_name or target.id
        repo.delete_user(session, target)
        return f"✅ {name} removed."
    if pending["action"] == "thread_delete":
        return _thread(session, pending["inbound"], user, "thread_delete",
                       {"short_id": pending["short_id"], "confirmed": True})
    return "Unknown action."


# ── Admin commands ──────────────────────────────────────────────────────────────

def _cmd_users(session: Session) -> str:
    users = repo.list_users(session)
    if not users:
        return "👥 No users yet."
    families = {f.id: f.name for f in repo.list_families(session)}
    lines = [f"👥 Users ({len(users)}):"]
    for i, u in enumerate(users, 1):
        channels = sorted({b.channel for b in repo.list_bindings(session, u.id)})
        fam = families.get(u.family_id, "no family") if u.family_id else "no family"
        lines.append(f"{i}. {_name(session, u)} [{u.role}] — {fam} · {', '.join(channels) or 'no channel'}")
    return "\n".join(lines)


def _cmd_families(session: Session) -> str:
    families = repo.list_families(session)
    if not families:
        return "No families yet."
    lines = [f"👨‍👩‍👧 Families ({len(families)}):"]
    for i, f in enumerate(families, 1):
        members = repo.get_family_members(session, f.id)
        group = repo.get_family_group(session, f.id)
        g = f" · group: {group.title or group.chat_id}" if group else ""
        lines.append(f"{i}. {f.name} — {len(members)} member(s){g}")
    return "\n".join(lines)


def _cmd_status(session: Session) -> str:
    from app.services.delivery_service import channel_status
    users = repo.list_users(session)
    admins = ", ".join(_name(session, a) for a in users if a.role == "admin")
    ch = channel_status()
    ch_lines = "\n".join(f"  {k}: {'✓' if v.get('ok') else '✗'} {v.get('detail', '')}" for k, v in ch.items())
    return (
        "📊 Hippo status\n"
        f"Users: {len(users)} · Families: {len(repo.list_families(session))}\n"
        f"Admins: {admins}\n"
        f"Channels:\n{ch_lines}"
    )


def _cmd_setrole(session: Session, admin: HippoUser, arg: str) -> str:
    parts = arg.rsplit(None, 1)
    if len(parts) < 2 or parts[1].lower() not in ("admin", "user"):
        return "Usage: /setrole <@user|name> admin|user"
    target = repo.find_user(session, parts[0])
    new_role = parts[1].lower()
    if not target:
        return f"❌ User {parts[0]} not found."
    if admin.id == target.id and new_role == "user":
        return "❌ Cannot demote yourself."
    if target.role == "admin" and new_role == "user" and repo.count_admins(session) <= 1:
        return "❌ Cannot demote the last admin."
    repo.update_user(session, target, role=new_role)
    return f"✅ {_name(session, target)} is now {new_role}."


def _cmd_remove(session: Session, admin: HippoUser, arg: str) -> str:
    if not arg:
        return "Usage: /remove <@user|name>"
    target = repo.find_user(session, arg)
    if not target:
        return f"❌ User {arg} not found."
    if admin.id == target.id:
        return "❌ Cannot remove yourself."
    if target.role == "admin" and repo.count_admins(session) <= 1:
        return "❌ Cannot remove the last admin."
    _pending_confirmations[admin.id] = {"action": "remove_user", "target": target.id}
    return f"⚠️ Remove {_name(session, target)}? This cannot be undone. Reply Y to confirm."


def _cmd_bindfamily(session: Session, inbound: Inbound, admin: HippoUser) -> str:
    if inbound.channel != "telegram" or inbound.chat_type != "group":
        return "Run /bindfamily inside the family's Telegram group."
    if not admin.family_id:
        return "❌ You are not in a family."
    family = repo.get_family_by_id(session, admin.family_id)
    repo.bind_group(session, inbound.chat_id, admin.family_id, title=None, bound_by=admin.id)
    return (f"✅ This group is now \"{family.name}\"'s family group. Family-wide messages will be posted here.\n"
            "Mention me (@{}) or reply to my messages to talk to me here.".format(bot_username() or "bot"))


def _cmd_unbindfamily(session: Session, inbound: Inbound) -> str:
    if repo.unbind_group(session, inbound.chat_id):
        return "✅ This group is no longer the family group."
    return "This group isn't bound to a family."
