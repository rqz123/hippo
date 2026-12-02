"""
Dispatch: channel-neutral routing of one inbound message.

    Inbound → bot command? → known user? → button action? → image (receipt)?
            → pending multi-turn session? → intent → skill service → reply
            → (no intent) affirmative → acknowledge_reminder
            → (no intent) LLM chat fallback

``dispatch`` returns the replies; the channel adapter delivers them (Telegram sends
them into the chat, Earshot speaks them). Nothing in here knows about a transport.

Multi-turn follow-up flow:
  next message + pending session exists:
    - cancel keyword  → clear pending, "Cancelled"
    - new intent      → clear pending, handle as fresh request
    - no new intent   → extract entities, merge, retry the service call
                        (up to MAX_RETRIES times, then give up)
"""

import base64
import logging
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional
from uuid import uuid4

import httpx
from sqlmodel import Session

from app.channels.base import Action, Inbound, Outbound
from app.core.config import Settings, get_settings
from app.models.account import HippoUser
from app.services.intent_service import detect_intent, extract_entities, is_affirmative
from app.services.pending_sessions import (
    MAX_RETRIES,
    PendingSession,
    clear as clear_pending,
    get as get_pending,
    is_cancel,
    save as save_pending,
)
from app.services.service_registry import ServiceRegistry

logger = logging.getLogger('hippo.dispatch')

# Module-level singleton — loaded once at startup
_registry = ServiceRegistry()

NOT_REGISTERED = (
    "Hi! I don't know you yet. Hippo is invite-only — ask a family admin "
    "for an invite link."
)


def get_registry() -> ServiceRegistry:
    return _registry


def _broadcast_to_brain(event: dict) -> None:
    """Fire-and-forget POST to Brain's /brain/events. Never raises, never blocks."""
    def _post():
        settings = get_settings()
        if not settings.brain_url or not settings.brain_api_key:
            return
        try:
            httpx.post(
                f"{settings.brain_url}/api/brain/events",
                json=event,
                headers={"X-API-Key": settings.brain_api_key},
                timeout=2.0,
            )
        except Exception as exc:
            logger.debug("Brain broadcast failed (non-fatal): %s", exc)

    threading.Thread(target=_post, daemon=True).start()


@dataclass
class _Ctx:
    session: Session
    inbound: Inbound
    user: HippoUser
    settings: Settings

    @property
    def key(self) -> str:
        return self.inbound.session_key


# ──────────────────────────────────────────────────────────────────
# Public entry point
# ──────────────────────────────────────────────────────────────────

def dispatch(session: Session, inbound: Inbound) -> list[Outbound]:
    """Route one inbound message; return the replies (possibly empty)."""
    settings = get_settings()
    if not settings.dispatch_enabled:
        return []

    user = session.get(HippoUser, inbound.user_id) if inbound.user_id else None
    text = (inbound.text or '').strip()

    # ── Bot commands (/start <token>, /invite, /help, ...) ────────────
    if text and inbound.action is None:
        from app.services.account_bot_service import handle_bot_command
        bot_reply = handle_bot_command(session, inbound, user)
        if bot_reply is not None:
            if isinstance(bot_reply, Outbound):
                return [bot_reply]
            return [Outbound(bot_reply, by='command')] if bot_reply else []

    if user is None:
        return [Outbound(NOT_REGISTERED, kind='system', by='system')]

    ctx = _Ctx(session, inbound, user, settings)

    # ── Button pressed / spoken answer to a pushed reminder ───────────
    if inbound.action is not None:
        action = inbound.action
        if action.intent:
            return _handle_fresh(ctx, {'intent': action.intent, 'entities': dict(action.entities)},
                                 original_text=action.label, by='action')
        text = (action.text or action.label or '').strip()

    # ── Image → receipt processing (no text required) ─────────────────
    if inbound.message_type == 'image' and inbound.media_path:
        return _handle_image(ctx)

    if not text:
        return []

    pending = get_pending(ctx.key)

    # ── Cancel? (only when a pending session exists) ──────────────────
    if pending and is_cancel(text):
        clear_pending(ctx.key)
        return [Outbound('Cancelled. Anything else I can help with?')]

    # ── Follow-up message (pending session exists) ────────────────────
    if pending:
        # Bare amount/number responses always complete the pending session.
        result = None if _is_likely_entity_only(text) else detect_intent(text)
        if result is not None and result['intent'] != pending.intent:
            logger.debug('New intent %s while pending %s for %s; dropping old pending',
                         result['intent'], pending.intent, ctx.key)
            clear_pending(ctx.key)
            return _handle_fresh(ctx, result, original_text=text)
        return _handle_followup(ctx, pending, text)

    # ── Fresh request ─────────────────────────────────────────────────
    result = detect_intent(text)
    if result is None:
        # Short messages might be an affirmative answer to a waiting reminder.
        if len(text) <= 20 and is_affirmative(text):
            return _handle_fresh(ctx, {'intent': 'acknowledge_reminder', 'entities': {}}, original_text=text)
        from app.services.chat_service import llm_chat_reply
        reply = llm_chat_reply(session, inbound.conversation_id, settings,
                               voice=inbound.channel == 'earshot', current_text=text)
        return [Outbound(reply, by='chat')]
    return _handle_fresh(ctx, result, original_text=text)


# ──────────────────────────────────────────────────────────────────
# Internal helpers
# ──────────────────────────────────────────────────────────────────

def _handle_image(ctx: _Ctx) -> list[Outbound]:
    """Forward a stored image to OurCents for receipt processing."""
    path = ctx.inbound.media_path
    try:
        content = path.read_bytes()
    except Exception as exc:
        logger.error('Image read failed for %s: %s', path, exc)
        return [Outbound("I couldn't read the image. Please try again.")]

    service = _registry.find_service('process_receipt_image')
    if service is None:
        logger.warning('No service registered for process_receipt_image')
        return [Outbound("Receipt processing isn't available right now.")]

    entities = {
        'image_data': base64.b64encode(content).decode(),
        'mime_type': ctx.inbound.media_mime or 'image/jpeg',
        'filename': path.name,
        'caption': ctx.inbound.text,
    }
    # Image processing (AI OCR) can take longer — use 60s timeout
    resp = _call_service(ctx, service, 'process_receipt_image', entities, timeout=60.0)
    if resp is None:
        return [Outbound("Receipt processing failed. Please try again.")]
    if resp.get('status') == 'success':
        _broadcast_create_event(ctx, 'process_receipt_image',
                                {'filename': path.name, 'caption': ctx.inbound.text}, resp)
    return _from_resp(resp)


def _handle_fresh(ctx: _Ctx, result: dict, original_text: str = '', by: str = 'intent') -> list[Outbound]:
    """Route a freshly-detected intent to the appropriate service."""
    intent: str = result['intent']
    entities: dict = dict(result.get('entities') or {})

    # For add_reminder, Thread's parser handles full natural language far better than
    # the Gateway's extractor — always pass the original text as the title.
    if intent == 'add_reminder' and original_text and by != 'action':
        entities['title'] = original_text

    service = _registry.find_service(intent)
    if service is None:
        logger.warning('No service registered for intent %s', intent)
        return [Outbound("I understood your request but that feature isn't available right now. "
                         "Please try again later.")]

    resp = _call_service(ctx, service, intent, entities)
    if resp is None:
        return [Outbound(f"{service['name']} is not responding right now. Please try again in a moment.")]

    if resp.get('error_code') == 'INSUFFICIENT_DATA':
        save_pending(ctx.key, intent, entities, service)
    elif resp.get('status') == 'success':
        _broadcast_create_event(ctx, intent, entities, resp)
    outs = _from_resp(resp, by=by)
    if intent == 'get_schedule' and outs and not outs[0].actions:
        from app.services.account_bot_service import schedule_actions
        outs[0].actions = schedule_actions(entities.get('date'))
    return outs


def _handle_followup(ctx: _Ctx, pending: PendingSession, text: str) -> list[Outbound]:
    """Merge new entities from the follow-up message and retry the service."""
    new_entities = extract_entities(text, pending.intent)
    # add_reminder: keep the raw follow-up text so the time parser sees the full phrase.
    if pending.intent == 'add_reminder' and 'title' not in new_entities:
        new_entities['time_hint'] = text
    merged = {**pending.entities, **new_entities}

    pending.retries += 1
    if pending.retries > MAX_RETRIES:
        clear_pending(ctx.key)
        return [Outbound("I'm having trouble understanding. Let's start over — what would you like to do?")]

    resp = _call_service(ctx, pending.service, pending.intent, merged)
    if resp is None:
        return [Outbound(f"{pending.service['name']} is not responding right now. Please try again.")]

    if resp.get('error_code') == 'INSUFFICIENT_DATA':
        pending.entities = merged      # keep retries counter
    else:
        clear_pending(ctx.key)
        if resp.get('status') == 'success':
            _broadcast_create_event(ctx, pending.intent, merged, resp)
    return _from_resp(resp)


def _broadcast_create_event(ctx: _Ctx, intent: str, entities: dict, resp: dict) -> None:
    """Fire a CREATE event to Brain after a successful skill execution."""
    family_id = ctx.user.family_id
    resp_data = resp.get('data') or {}
    enriched = {k: v for k, v in entities.items() if k != 'image_data'}
    for key in ('intent_vector', 'thread_id', 'expense_id', 'merchant_name', 'amount',
                'category', 'currency', 'trigger', 'acl_tier'):
        if isinstance(resp_data, dict) and resp_data.get(key) is not None:
            enriched[key] = resp_data[key]
    _broadcast_to_brain({
        'event_action': 'CREATE',
        'event_type': intent,
        'service': 'ourcents' if intent in ('add_expense', 'add_income', 'process_receipt_image') else 'thread',
        'subject': f"hippo.family.{family_id}.events.create" if family_id else "hippo.events.create",
        'entities': enriched,
        'user_id': ctx.user.id,
        'family_id': family_id,
        'source': ctx.inbound.source,
        'timestamp': datetime.now(timezone.utc).isoformat(),
    })


_SHORT_ANSWERS = {'yes', 'y', 'yeah', 'yep', 'ok', 'okay', 'sure', 'no', 'n', 'nope', '好', '好的', '是', '是的',
                  '对', '嗯', '行', '可以', '确认', '确定', '删吧', '不', '不是', '不对'}


def _is_likely_entity_only(text: str) -> bool:
    """True when the text is a bare answer to the pending question — an amount ("15块") or a
    yes/no ("yes", "好的") — with no new intent of its own."""
    t = re.sub(r'[\s!.。！~]+$', '', text.strip().lower())
    return t in _SHORT_ANSWERS or bool(re.match(r'^[\$¥€£＄]?\s*\d+(?:\.\d{1,2})?\s*[元块钱万]?$', t))


def build_payload(user: HippoUser, intent: str, entities: dict, source: str,
                  conversation_id: Optional[int] = None) -> dict:
    """The Hippo Service Interface request body (shared by dispatch and bot commands)."""
    return {
        'request_id': str(uuid4()),
        'user_id': user.id,
        'family_id': user.family_id,
        'user_name': user.display_name,
        'source': source,
        'intent': intent,
        'entities': entities,
        'session': {'conversation_id': conversation_id},
        'timestamp': datetime.now(timezone.utc).isoformat(),
    }


def call_service(service: dict, payload: dict, timeout: float = 15.0) -> Optional[dict]:
    """POST to /hippo/execute and return the parsed JSON, or None on error."""
    try:
        r = httpx.post(
            f"{service['url']}/hippo/execute",
            json=payload,
            headers={'X-Hippo-API-Key': service['api_key']},
            timeout=timeout,
        )
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        logger.error('Dispatch to %s failed: %s', service['name'], exc)
        return None


def _call_service(ctx: _Ctx, service: dict, intent: str, entities: dict, timeout: float = 15.0) -> Optional[dict]:
    payload = build_payload(ctx.user, intent, entities, ctx.inbound.source, ctx.inbound.conversation_id)
    from app.services import ai_client
    if ai_client.mode('chat') == 'local':
        timeout = max(timeout, 60.0)  # a skill may ask Earshot's model, ~10 s a call, one at a time
    return call_service(service, payload, timeout=timeout)


def _from_resp(resp: dict, by: str = 'intent') -> list[Outbound]:
    text: str = resp.get('message', '') or ''
    if not text:
        return []
    actions = [Action(label=q) for q in (resp.get('quick_replies') or [])]
    return [Outbound(text, actions=actions, by=by)]
