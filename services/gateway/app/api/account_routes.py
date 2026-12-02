"""
Hippo account administration REST API (web admin, JWT login).

The very first family + admin is created with POST /api/hippo/bootstrap, which returns
a Telegram invite link; the person who opens it becomes the admin.
"""

import logging
import os
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel
from sqlmodel import Session

import app.repositories.account_repository as repo
from app.core.config import get_settings
from app.db.session import get_session
from app.models.account import HippoUser, InviteToken
from app.schemas.account import (
    BindingOut,
    BootstrapRequest,
    DeviceCreate,
    DeviceOut,
    DevicePaired,
    DeviceUpdate,
    FamilyCreate,
    FamilyDetailOut,
    FamilyOut,
    FamilyUpdate,
    InviteCreate,
    InviteOut,
    OverviewOut,
    UserOut,
    UserUpdate,
)
from app.services import delivery_service
from app.services.account_bot_service import bot_username, create_invite, invite_link
from app.services.auth_service import get_current_admin

logger = logging.getLogger("hippo.account_routes")

hippo_router = APIRouter(prefix="/api/hippo", tags=["hippo"], dependencies=[Depends(get_current_admin)])


def _err(code: int, key: str, message: str) -> HTTPException:
    return HTTPException(status_code=code, detail={"code": key, "message": message})


def _user_out(session: Session, u: HippoUser) -> UserOut:
    out = UserOut.model_validate(u)
    out.bindings = [BindingOut.model_validate(b) for b in repo.list_bindings(session, u.id)]
    return out


def _invite_out(t: InviteToken) -> InviteOut:
    return InviteOut(
        token_id=t.token_id, family_id=t.family_id, invitee_name=t.invitee_name, role=t.role,
        status=t.status, link=invite_link(t.token_id), created_at=t.created_at,
        expires_at=t.expires_at, used_by_user_id=t.used_by_user_id,
    )


def _user_or_404(session: Session, user_id: str) -> HippoUser:
    user = repo.get_user_by_id(session, user_id)
    if not user:
        raise _err(404, "USER_NOT_FOUND", f"No user {user_id}")
    return user


def _family_or_404(session: Session, family_id: str):
    family = repo.get_family_by_id(session, family_id)
    if not family:
        raise _err(404, "FAMILY_NOT_FOUND", f"Family {family_id} not found")
    return family


# ── Overview / bootstrap ───────────────────────────────────────────────────────

@hippo_router.get("/overview", response_model=OverviewOut)
def overview(session: Session = Depends(get_session)):
    status_ = delivery_service.channel_status()
    return OverviewOut(
        initialized=repo.has_any_user(session),
        bot_username=bot_username(),
        channels=status_,
        families=[FamilyOut.model_validate(f) for f in repo.list_families(session)],
        users=[_user_out(session, u) for u in repo.list_users(session)],
    )


@hippo_router.post("/bootstrap", response_model=InviteOut)
def bootstrap(body: BootstrapRequest, session: Session = Depends(get_session)):
    """Create the first family and an admin invite link (only while nobody has joined)."""
    if repo.has_any_user(session):
        raise _err(409, "BOOTSTRAP_ALREADY_DONE", "Hippo already has users; invite people from the admin panel")
    family = next(iter(repo.list_families(session)), None) or repo.create_family(session, body.family_name.strip())
    if family.name != body.family_name.strip():
        family = repo.update_family(session, family, name=body.family_name.strip())
    for t in repo.list_invite_tokens(session, family.id):
        if t.status == "pending" and t.role == "admin":
            t.status = "expired"  # only one live admin link at a time
            session.add(t)
    session.commit()
    token_id, _ = create_invite(session, family.id, "system", body.admin_name.strip(), role="admin")
    return _invite_out(repo.get_invite_token(session, token_id))


# ── Users ──────────────────────────────────────────────────────────────────────

@hippo_router.get("/users", response_model=list[UserOut])
def list_users(session: Session = Depends(get_session)):
    return [_user_out(session, u) for u in repo.list_users(session)]


@hippo_router.get("/users/{user_id}", response_model=UserOut)
def get_user(user_id: str, session: Session = Depends(get_session)):
    return _user_out(session, _user_or_404(session, user_id))


@hippo_router.patch("/users/{user_id}", response_model=UserOut)
def update_user(user_id: str, body: UserUpdate, session: Session = Depends(get_session)):
    user = _user_or_404(session, user_id)
    updates = {k: v for k, v in body.model_dump().items() if k in body.model_fields_set}
    if "role" in updates:
        if updates["role"] not in ("user", "admin"):
            raise _err(422, "ROLE_INVALID", "Role must be 'user' or 'admin'")
        if user.role == "admin" and updates["role"] == "user" and repo.count_admins(session) <= 1:
            raise _err(403, "LAST_ADMIN_PROTECTED", "Cannot demote the last admin")
    if updates.get("family_id") is not None:
        _family_or_404(session, updates["family_id"])
    return _user_out(session, repo.update_user(session, user, **updates))


@hippo_router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(user_id: str, session: Session = Depends(get_session)):
    user = _user_or_404(session, user_id)
    if user.role == "admin" and repo.count_admins(session) <= 1:
        raise _err(403, "LAST_ADMIN_PROTECTED", "Cannot delete the last admin")
    repo.delete_user(session, user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Families ───────────────────────────────────────────────────────────────────

@hippo_router.get("/families", response_model=list[FamilyOut])
def list_families(session: Session = Depends(get_session)):
    return repo.list_families(session)


@hippo_router.post("/families", response_model=FamilyOut, status_code=status.HTTP_201_CREATED)
def create_family(body: FamilyCreate, session: Session = Depends(get_session)):
    return repo.create_family(session, body.name)


@hippo_router.get("/families/{family_id}", response_model=FamilyDetailOut)
def get_family(family_id: str, session: Session = Depends(get_session)):
    family = _family_or_404(session, family_id)
    group = repo.get_family_group(session, family_id)
    return FamilyDetailOut(
        **FamilyOut.model_validate(family).model_dump(),
        members=[_user_out(session, m) for m in repo.get_family_members(session, family_id)],
        telegram_group=(group.title or group.chat_id) if group else None,
    )


@hippo_router.patch("/families/{family_id}", response_model=FamilyOut)
def update_family(family_id: str, body: FamilyUpdate, session: Session = Depends(get_session)):
    return repo.update_family(session, _family_or_404(session, family_id), name=body.name)


@hippo_router.delete("/families/{family_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_family(family_id: str, session: Session = Depends(get_session)):
    repo.delete_family(session, _family_or_404(session, family_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Invites ────────────────────────────────────────────────────────────────────

@hippo_router.get("/invites", response_model=list[InviteOut])
def list_invites(family_id: Optional[str] = None, session: Session = Depends(get_session)):
    return [_invite_out(t) for t in repo.list_invite_tokens(session, family_id)]


@hippo_router.post("/invites", response_model=InviteOut, status_code=status.HTTP_201_CREATED)
def create_invite_endpoint(body: InviteCreate, session: Session = Depends(get_session)):
    _family_or_404(session, body.family_id)
    if body.role not in ("user", "admin"):
        raise _err(422, "ROLE_INVALID", "Role must be 'user' or 'admin'")
    token_id, _ = create_invite(session, body.family_id, "system", body.invitee_name.strip(), role=body.role)
    return _invite_out(repo.get_invite_token(session, token_id))


@hippo_router.delete("/invites/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_invite(token_id: str, session: Session = Depends(get_session)):
    token = repo.get_invite_token(session, token_id)
    if token is None:
        raise _err(404, "INVITE_NOT_FOUND", "No such invite")
    if token.status == "pending":
        token.status = "expired"
        session.add(token)
        session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Earshot devices ────────────────────────────────────────────────────────────

def _device_out(session: Session, dev) -> DeviceOut:
    ch = delivery_service.get_channel("earshot")
    user = repo.get_user_by_id(session, dev.user_id)
    return DeviceOut(
        device_id=dev.device_id, user_id=dev.user_id, user_name=user.display_name if user else None,
        label=dev.label, speak_pushes=dev.speak_pushes,
        online=bool(ch and ch.is_online(dev.device_id)), last_seen=dev.last_seen,
    )


@hippo_router.get("/earshot/devices", response_model=list[DeviceOut])
def list_devices(session: Session = Depends(get_session)):
    return [_device_out(session, d) for d in repo.list_devices(session)]


@hippo_router.post("/earshot/devices", response_model=DevicePaired, status_code=status.HTTP_201_CREATED)
def pair_device(body: DeviceCreate, session: Session = Depends(get_session)):
    """Create (or re-key) a device. The key is shown once."""
    _user_or_404(session, body.user_id)
    device_id = "".join(c for c in body.device_id if c.isalnum() or c in "_.-")
    if not device_id:
        raise _err(422, "DEVICE_ID_INVALID", "device_id may contain letters, digits, _ . -")
    dev, key = repo.pair_device(session, device_id, body.user_id, label=body.label)
    url = os.environ.get("HIPPO_PUBLIC_URL", "http://127.0.0.1:8000")
    return DevicePaired(
        **_device_out(session, dev).model_dump(), api_key=key,
        env=f"HIPPO_URL={url}\nHIPPO_DEVICE_ID={dev.device_id}\nHIPPO_DEVICE_KEY={key}\n"
            + (f"HIPPO_LLM_KEY={get_settings().earshot_llm_key}\n" if get_settings().earshot_llm_key else ""),
    )


@hippo_router.patch("/earshot/devices/{device_id}", response_model=DeviceOut)
def update_device(device_id: str, body: DeviceUpdate, session: Session = Depends(get_session)):
    dev = repo.get_device(session, device_id)
    if dev is None:
        raise _err(404, "DEVICE_NOT_FOUND", "No such device")
    if body.user_id is not None:
        _user_or_404(session, body.user_id)
        dev.user_id = body.user_id
        repo.bind_channel(session, body.user_id, "earshot", device_id, chat_id=device_id)
    if body.speak_pushes is not None:
        dev.speak_pushes = body.speak_pushes
    if body.label is not None:
        dev.label = body.label
    session.add(dev)
    session.commit()
    session.refresh(dev)
    return _device_out(session, dev)


@hippo_router.delete("/earshot/devices/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_device(device_id: str, session: Session = Depends(get_session)):
    if not repo.delete_device(session, device_id):
        raise _err(404, "DEVICE_NOT_FOUND", "No such device")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── OurCents web access ────────────────────────────────────────────────────────

@hippo_router.post("/ourcents-token")
def ourcents_token(family_id: Optional[str] = None, session: Session = Depends(get_session)):
    """Get an OurCents JWT scoped to an Hippo family (the web OurCents pages use it)."""
    from app.services.dispatch_service import get_registry
    family = _family_or_404(session, family_id) if family_id else next(iter(repo.list_families(session)), None)
    if family is None:
        raise _err(409, "NO_FAMILY", "Create a family first")
    svc = get_registry().find_service("add_expense")
    if svc is None:
        raise _err(503, "OURCENTS_UNAVAILABLE", "OurCents is not configured")
    try:
        r = httpx.post(f"{svc['url']}/hippo/web-token", json={"hippo_family_id": family.id},
                       headers={"X-Hippo-API-Key": svc["api_key"]}, timeout=10.0)
        r.raise_for_status()
    except Exception as exc:
        raise _err(502, "OURCENTS_UNAVAILABLE", f"OurCents error: {exc}")
    return {**r.json(), "family_name": family.name}


# ── Danger zone ────────────────────────────────────────────────────────────────

@hippo_router.delete("/admin/clear-all-data", status_code=status.HTTP_204_NO_CONTENT)
def clear_all_data(session: Session = Depends(get_session)) -> Response:
    """Clear conversations, receipts and threads. Users, families and devices are kept."""
    from app.repositories.chat_repository import delete_all_conversations
    from app.services.dispatch_service import get_registry

    delete_all_conversations(session)
    failures: list[str] = []
    for intent in ("add_expense", "add_reminder"):
        svc = get_registry().find_service(intent)
        if not svc:
            continue
        url = svc["url"].rstrip("/") + "/hippo/admin/clear"
        try:
            r = httpx.delete(url, headers={"X-Hippo-API-Key": svc["api_key"]}, timeout=10.0)
            if r.status_code not in (200, 204):
                failures.append(f"{url} returned {r.status_code}")
        except Exception as exc:
            failures.append(f"{url} unreachable: {exc}")
    if failures:
        raise HTTPException(status_code=500, detail=f"Partial clear failure: {'; '.join(failures)}")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@hippo_router.delete("/admin/clear-logs", status_code=status.HTTP_204_NO_CONTENT)
def clear_logs(session: Session = Depends(get_session)) -> Response:
    """Clear chat conversations and messages only."""
    from app.repositories.chat_repository import delete_all_conversations
    delete_all_conversations(session)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── AI settings (local / cloud per feature) ───────────────────────────────────

class AISettingUpdate(BaseModel):
    feature: str
    mode: str


def _ai_overview(session: Session) -> dict:
    from app.services import ai_settings, earshot_launcher
    health = earshot_launcher.health() if get_settings().earshot_llm_key else None
    features = []
    for key, f in ai_settings.FEATURES.items():
        mode, at = ai_settings.get(session, key)
        features.append({
            "feature": key, "label": f["label"], "mode": mode, "changed_at": at or None,
            "local_available": f["local"], "cloud_available": f["cloud"],
            "local_note": f.get("local_note"), "cloud_note": f.get("cloud_note"),
            "synced_with": f.get("synced"), "kind": f.get("kind", "mode"),
        })
    ch = delivery_service.get_channel("earshot")
    devices = ch.status().get("devices", {}) if ch else {}
    return {"features": features,
            "local_model": {"reachable": health is not None, "ready": bool(health and health.get("llm_ready")),
                            "model": (health or {}).get("model"), "configured": bool(get_settings().earshot_llm_key)},
            "earshot_devices": devices}


class KnownNames(BaseModel):
    names: list[str]


@hippo_router.get("/known-names")
def get_known_names(session: Session = Depends(get_session)):
    """Names the voice fix should know (besides the family members)."""
    from app.repositories import chat_repository as chats
    raw = chats.get_state(session, "known_names") or ""
    return {"names": [n for n in raw.splitlines() if n.strip()]}


@hippo_router.put("/known-names")
def put_known_names(body: KnownNames, session: Session = Depends(get_session)):
    from app.repositories import chat_repository as chats
    names = [n.strip()[:80] for n in body.names if n.strip()][:200]
    chats.set_state(session, "known_names", "\n".join(names))
    return {"names": names}


@hippo_router.get("/ai-settings")
def get_ai_settings(session: Session = Depends(get_session)):
    return _ai_overview(session)


@hippo_router.put("/ai-settings")
def put_ai_settings(body: AISettingUpdate, session: Session = Depends(get_session)):
    from app.services import ai_settings
    try:
        ai_settings.set_mode(session, body.feature, body.mode)
    except (KeyError, ValueError) as exc:
        raise _err(400, "AI_SETTING_INVALID", str(exc))
    return _ai_overview(session)
