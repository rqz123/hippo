import logging
import os
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from fastapi.responses import FileResponse
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, model_validator
from sqlmodel import Session

from app.channels.base import Action, Outbound
from app.core.config import get_settings
from app.db.session import get_session
from app.repositories import account_repository as repo
from app.repositories.auth_repository import get_admin_user
from app.repositories.chat_repository import (
    clear_conversation_messages,
    count_family_inbound,
    delete_all_conversations,
    delete_conversation,
    get_conversation_or_404,
    list_conversation_messages,
    list_conversations,
    mark_conversation_read,
    window_start,
)
from app.schemas.auth import LoginResponse, TokenPayload
from app.schemas.chat import ConversationRead, MessageRead
from app.services import delivery_service
from app.services.auth_service import build_login_response, get_current_admin
from app.services.media_service import get_media_path


auth_router = APIRouter(tags=["auth"])
conversation_router = APIRouter(tags=["conversations"])
internal_router = APIRouter(tags=["internal"])
channel_router = APIRouter(tags=["channels"])
logger = logging.getLogger("hippo.api")


# ── Auth ──────────────────────────────────────────────────────────────────────

@auth_router.post("/auth/login", response_model=LoginResponse)
def login(
    response: Response,
    form_data: OAuth2PasswordRequestForm = Depends(),
    session: Session = Depends(get_session),
) -> LoginResponse:
    admin = get_admin_user(session, form_data.username)
    if admin is None:
        logger.warning("Admin login failed for user=%s", form_data.username)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    return build_login_response(response, admin, form_data.password)


@auth_router.get("/auth/me", response_model=TokenPayload)
def me(admin: TokenPayload = Depends(get_current_admin)) -> TokenPayload:
    return admin


# ── Conversation log (read-only for the web admin) ────────────────────────────

@conversation_router.get("/conversations", response_model=list[ConversationRead])
def get_conversations(
    _: TokenPayload = Depends(get_current_admin),
    session: Session = Depends(get_session),
) -> list[ConversationRead]:
    return list_conversations(session)


@conversation_router.get("/conversations/{conversation_id}/messages", response_model=list[MessageRead])
def get_messages(
    conversation_id: int,
    _: TokenPayload = Depends(get_current_admin),
    session: Session = Depends(get_session),
) -> list[MessageRead]:
    get_conversation_or_404(session, conversation_id)
    mark_conversation_read(session, conversation_id)
    return list_conversation_messages(session, conversation_id)


@conversation_router.delete("/conversations/{conversation_id}/messages", status_code=status.HTTP_204_NO_CONTENT)
def clear_messages(
    conversation_id: int,
    _: TokenPayload = Depends(get_current_admin),
    session: Session = Depends(get_session),
) -> Response:
    clear_conversation_messages(session, get_conversation_or_404(session, conversation_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@conversation_router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_conversation_endpoint(
    conversation_id: int,
    _: TokenPayload = Depends(get_current_admin),
    session: Session = Depends(get_session),
) -> Response:
    delete_conversation(session, get_conversation_or_404(session, conversation_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@conversation_router.delete("/conversations", status_code=status.HTTP_204_NO_CONTENT)
def delete_all_conversations_endpoint(
    _: TokenPayload = Depends(get_current_admin),
    session: Session = Depends(get_session),
) -> Response:
    delete_all_conversations(session)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@conversation_router.get("/media/{filename}")
def serve_media(filename: str, _: TokenPayload = Depends(get_current_admin)) -> FileResponse:
    path = get_media_path(filename)
    if path is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Media file not found")
    return FileResponse(path)


# ── Internal: service → user push ─────────────────────────────────────────────

class PushAction(BaseModel):
    label: str
    intent: Optional[str] = None
    entities: dict = {}
    text: Optional[str] = None


class ServicePushRequest(BaseModel):
    user_id: Optional[str] = None       # one user (all their channels) ...
    family_id: Optional[str] = None     # ... or a whole family (family group, else every member)
    message: str
    source_service: str
    kind: str = "nudge"                 # reminder | nudge | system
    actions: list[PushAction] = []      # buttons (executed directly when intent is set)
    quick_replies: list[str] = []       # plain text quick replies (legacy form)

    @model_validator(mode="after")
    def _target(self):
        if not self.user_id and not self.family_id:
            raise ValueError("user_id or family_id is required")
        return self


def _internal_keys() -> set[str]:
    s = get_settings()
    return {k for k in (s.ourcents_api_key, s.thread_api_key, s.hippo_internal_key, s.brain_api_key) if k}


def _require_internal(key: Optional[str]) -> None:
    keys = _internal_keys()
    if not keys or key not in keys:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid key")


@internal_router.post("/internal/push", status_code=status.HTTP_204_NO_CONTENT)
def receive_service_push(
    payload: ServicePushRequest,
    x_hippo_api_key: Optional[str] = Header(default=None),
    session: Session = Depends(get_session),
) -> Response:
    """Brain / Thread / OurCents push a message to a user (fan-out over their channels)."""
    _require_internal(x_hippo_api_key)
    actions = [Action(label=a.label, intent=a.intent, entities=a.entities, text=a.text) for a in payload.actions]
    actions += [Action(label=q) for q in payload.quick_replies]
    msg = Outbound(payload.message, actions=actions, kind=payload.kind, by="system")
    if payload.user_id:
        if repo.get_user_by_id(session, payload.user_id) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown user")
        delivered = delivery_service.deliver_to_user(session, payload.user_id, msg)
    else:
        delivered = delivery_service.deliver_to_family(session, payload.family_id, msg)
    if not delivered:
        # Nothing could deliver it — let the caller (Brain) retry later.
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="No channel delivered the message")
    logger.info("Push from %s delivered via %s", payload.source_service, ",".join(delivered))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@internal_router.post("/internal/location_heartbeat", status_code=status.HTTP_204_NO_CONTENT)
def receive_location_heartbeat(
    payload: dict,
    x_hippo_api_key: Optional[str] = Header(default=None),
) -> Response:
    """Brain sends geofence heartbeat config; logged for future mobile clients."""
    _require_internal(x_hippo_api_key)
    logger.info(
        "Geofence heartbeat config received — interval=%ss, active=%s",
        payload.get("interval_seconds", 300),
        payload.get("active_geofences", 0),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@internal_router.get("/internal/traffic/{family_id}")
def get_family_traffic(
    family_id: str,
    window_minutes: int = 5,
    x_hippo_api_key: Optional[str] = Header(default=None),
    session: Session = Depends(get_session),
) -> dict:
    """Inbound message count of a family's members in the window (Brain Observer Mode)."""
    _require_internal(x_hippo_api_key)
    member_ids = [u.id for u in repo.get_family_members(session, family_id)]
    count = count_family_inbound(session, member_ids, window_start(window_minutes))
    return {"family_id": family_id, "message_count": count, "window_minutes": window_minutes}


# ── Channel status (used by status.sh; no secrets) ────────────────────────────

@channel_router.get("/channels/status")
def channels_status() -> dict:
    status_ = delivery_service.channel_status()
    for v in status_.values():
        v.pop("online", None)
    return status_


# ── Log viewer (admin only) ───────────────────────────────────────────────────

_file_parents = Path(__file__).resolve().parents
_LOG_DIR = Path(os.environ.get("LOG_DIR") or (
    _file_parents[4] / ".logs" if len(_file_parents) > 4 else Path("/tmp/hippo-logs")
))
_ALLOWED_SERVICES = {"gateway", "ourcents", "thread", "brain"}


@auth_router.get("/logs/{service}", dependencies=[Depends(get_current_admin)])
def get_logs(service: str, lines: int = 300):
    if service not in _ALLOWED_SERVICES:
        raise HTTPException(status_code=404, detail="Unknown service")
    log_file = _LOG_DIR / f"{service}.log"
    if not log_file.exists():
        return {"service": service, "lines": []}
    all_lines = log_file.read_text(errors="replace").splitlines()
    return {"service": service, "lines": all_lines[-lines:]}


# ── AI settings for the other services (Thread, OurCents, Brain) ──────────────

@internal_router.get("/internal/ai-settings")
def internal_ai_settings(
    x_hippo_api_key: Optional[str] = Header(default=None),
    session: Session = Depends(get_session),
) -> dict:
    """{"chat": "local"|"cloud", ...}; local language calls go to Earshot (EARSHOT_URL, EARSHOT_LLM_KEY)."""
    _require_internal(x_hippo_api_key)
    from app.services import ai_settings
    return ai_settings.all_settings(session)


@internal_router.post("/internal/ai/ensure-local")
def internal_ensure_local(x_hippo_api_key: Optional[str] = Header(default=None)) -> dict:
    """Start Earshot / wait for its model (a service's local call failed)."""
    _require_internal(x_hippo_api_key)
    from app.services import earshot_launcher
    return {"ready": earshot_launcher.ensure_local()}
