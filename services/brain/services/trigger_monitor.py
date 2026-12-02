"""
Trigger Monitor — Brain worker #6.

Responsibilities:
  - on_startup_misfire_check(): Patch A — scan for past-due triggers missed during downtime
  - run_trigger_monitor(): every 15s — fire due triggers with Weaving context (Patch D: atomic CAS)
  - scan_awaiting_timeouts(): every 60s — expire awaiting threads past their ack_timeout_at
"""

import logging
import os
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import httpx
from croniter import croniter
from sqlalchemy import select

from config import get_settings
from database import engine, weavings
from services.decision_arbiter import arbitrate

logger = logging.getLogger("brain.trigger_monitor")

_NUDGE_LEVEL = 2           # L2: explicit trigger nudge
_MISFIRE_INQUIRY_MAX = timedelta(hours=2)
_MISFIRE_FIRE_MAX = timedelta(minutes=15)


# ---------------------------------------------------------------------------
# Thread service helpers
# ---------------------------------------------------------------------------

def _thread_headers() -> dict:
    return {"X-Hippo-API-Key": get_settings().thread_api_key}


def _get_triggers(endpoint: str, **params) -> list[dict]:
    settings = get_settings()
    try:
        r = httpx.get(
            f"{settings.thread_url}/triggers/{endpoint}",
            params=params or None,
            headers=_thread_headers(),
            timeout=5.0,
        )
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        logger.warning("Failed to fetch triggers/%s: %s", endpoint, exc)
        return []


def _cas_status(thread_id: str, expected: str, new_status: str, **extra) -> bool:
    """Atomic compare-and-swap on trigger ack_status. Returns True on success."""
    settings = get_settings()
    payload = {"expected_status": expected, "new_status": new_status, **extra}
    try:
        r = httpx.patch(
            f"{settings.thread_url}/threads/{thread_id}/trigger-status",
            json=payload,
            headers=_thread_headers(),
            timeout=5.0,
        )
        return r.status_code == 200
    except Exception as exc:
        logger.warning("CAS update failed for thread %s: %s", thread_id, exc)
        return False


def _reminder_actions(thread: dict) -> list[dict]:
    """Buttons attached to a fired reminder (Telegram inline keyboard / Earshot voice ack)."""
    sid = thread.get("short_id")
    if sid is None:
        return []
    return [
        {"label": "✅ Done", "intent": "acknowledge_reminder", "entities": {"short_id": sid}},
        {"label": "⏰ In 10 min", "intent": "snooze_thread", "entities": {"short_id": sid, "delay_minutes": 10}},
        {"label": "✖️ Dismiss", "intent": "dismiss_thread", "entities": {"short_id": sid}},
    ]


def _push(user_id: str, message: str, actions: list[dict] | None = None, kind: str = "nudge") -> bool:
    """Send a nudge to the user via Gateway internal push (fan-out to all their channels)."""
    settings = get_settings()
    try:
        r = httpx.post(
            f"{settings.gateway_url}/api/internal/push",
            json={
                "user_id": user_id,
                "message": message,
                "source_service": "brain",
                "kind": kind,
                "actions": actions or [],
            },
            headers={"X-Hippo-API-Key": settings.hippo_internal_key},
            timeout=10.0,
        )
        return r.status_code == 204
    except Exception as exc:
        logger.warning("Push failed for %s: %s", user_id, exc)
        return False


# ---------------------------------------------------------------------------
# Weaving context
# ---------------------------------------------------------------------------

def _get_confirmed_weavings(thread_id: str, family_id: str | None) -> list[dict]:
    if not family_id:
        return []
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                select(weavings).where(
                    weavings.c.family_id == family_id,
                    weavings.c.source_thread_id == thread_id,
                    weavings.c.status == "confirmed",
                )
            ).mappings().all()
        return [dict(r) for r in rows[:3]]
    except Exception as exc:
        logger.warning("Failed to fetch weavings for thread %s: %s", thread_id, exc)
        return []


_TZ = os.environ.get("THREAD_DEFAULT_TIMEZONE") or os.environ.get("NUDGE_DEFAULT_TIMEZONE") or "America/Los_Angeles"


def _event_line(thread: dict) -> str | None:
    """A plan reminded ahead of time: "Lunch with Anna — at 12:00 PM (in 30 min)"."""
    t = thread.get("trigger") or {}
    event_at, fire_at = t.get("event_at"), t.get("fire_at")
    if not event_at or event_at == fire_at:
        return None
    try:
        event = datetime.fromisoformat(event_at.replace("Z", "+00:00"))
        if event.tzinfo is None:
            event = event.replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    name = thread.get("title") or thread.get("content", "")
    if t.get("all_day"):  # reminded the evening before: "Tomorrow (Thu 12/10): Anna …"
        local = event.astimezone(ZoneInfo(_TZ))
        days = (local.date() - datetime.now(ZoneInfo(_TZ)).date()).days
        label = {0: "Today", 1: "Tomorrow"}.get(days, local.strftime("%A"))
        return f"{label} ({local:%a %-m/%-d}): {name}"
    minutes = round((event - datetime.now(timezone.utc)).total_seconds() / 60)
    when = event.astimezone(ZoneInfo(_TZ)).strftime("%-I:%M %p")
    soon = f" (in {minutes} min)" if 0 < minutes <= 120 else ""
    return f"{name} — at {when}{soon}"


def _build_message(thread: dict, context_weavings: list[dict]) -> str:
    content = _event_line(thread) or thread.get("content", "")
    # ACL guard: omit weavings whose related thread is user_private.
    # Weaving Detector already prevents user_private cross-user weavings at creation
    # time, but check here as a safety net for legacy data.
    visible = [
        w for w in context_weavings
        if w.get("acl_tier", "shared") != "user_private"
    ]
    if not visible:
        return content
    titles = [w.get("title", "") for w in visible if w.get("title")]
    if not titles:
        return content
    related = "; ".join(titles[:3])
    return f"{content}\n\n(Related: {related})"


# ---------------------------------------------------------------------------
# Patch A: startup misfire check
# ---------------------------------------------------------------------------

def on_startup_misfire_check() -> None:
    """Scan for triggers that were pending but missed during downtime."""
    logger.info("Running startup misfire check")
    now = datetime.now(timezone.utc)
    # Fetch with a large window to capture everything past-due
    candidates = _get_triggers("pending", lookahead_minutes=60 * 24 * 365)

    past_due = []
    for t in candidates:
        fire_at_str = (t.get("trigger") or {}).get("fire_at")
        if not fire_at_str:
            continue
        try:
            fire_at = datetime.fromisoformat(fire_at_str.replace("Z", "+00:00"))
            if fire_at.tzinfo is None:
                fire_at = fire_at.replace(tzinfo=timezone.utc)
            if fire_at < now:
                past_due.append((t, fire_at))
        except Exception:
            continue

    logger.info("Misfire check: %d past-due trigger(s)", len(past_due))

    for thread, fire_at in past_due:
        thread_id = thread["thread_id"]
        trigger = thread.get("trigger", {})
        user_id = thread.get("trigger_source")
        delay = now - fire_at

        if delay <= _MISFIRE_FIRE_MAX:
            # Small delay: leave as pending — run_trigger_monitor will fire it next cycle
            logger.info("Misfire: thread %s delayed %s, will re-fire", thread_id, delay)
        elif delay <= _MISFIRE_INQUIRY_MAX:
            # Moderate delay: ask the user
            if user_id:
                content = thread.get("content", "")[:60]
                _push(user_id, f'Earlier reminder: "{content}". Still relevant?')
            _cas_status(thread_id, "pending", "expired")
        else:
            # Long delay: mark expired and reschedule recurring
            _handle_expiry(thread_id, trigger, now, skip_followup=True)


# ---------------------------------------------------------------------------
# Main monitor loop
# ---------------------------------------------------------------------------

def _is_due(trigger: dict, now: datetime) -> bool:
    """True when the trigger's fire_at is not in the future (no fire_at: due)."""
    fire_at_str = (trigger or {}).get("fire_at")
    if not fire_at_str:
        return True
    try:
        fire_at = datetime.fromisoformat(fire_at_str.replace("Z", "+00:00"))
    except ValueError:
        return True
    if fire_at.tzinfo is None:
        fire_at = fire_at.replace(tzinfo=timezone.utc)
    return fire_at <= now


def run_trigger_monitor() -> None:
    """Scan for threads due to fire and send contextual nudges (runs every 15s)."""
    candidates = _get_triggers("pending", lookahead_minutes=5)
    if not candidates:
        return

    now = datetime.now(timezone.utc)
    logger.debug("Trigger monitor: %d candidate(s)", len(candidates))

    for thread in candidates:
        thread_id = thread["thread_id"]
        trigger = thread.get("trigger", {})
        if not _is_due(trigger, now):
            continue  # fetched with a lookahead; fire only once fire_at has passed
        user_id = thread.get("trigger_source")
        family_id = thread.get("family_id")

        if not user_id:
            continue

        # Patch D: atomic CAS — claim the thread before anyone else
        if not _cas_status(thread_id, "pending", "firing"):
            logger.debug("Thread %s already claimed, skipping", thread_id)
            continue

        try:
            ctx = _get_confirmed_weavings(thread_id, family_id)
            message = _build_message(thread, ctx)

            verdict = arbitrate(
                family_id=family_id or user_id,
                user_id=user_id,
                level=_NUDGE_LEVEL,
            )

            if verdict == "APPROVED":
                success = _push(user_id, message, _reminder_actions(thread), kind="reminder")
                if success:
                    timeout_at = (now + timedelta(hours=2)).isoformat()
                    _cas_status(thread_id, "firing", "awaiting", ack_timeout_at=timeout_at)
                    logger.info("Fired nudge: thread %s → %s", thread_id, user_id)
                else:
                    _cas_status(thread_id, "firing", "pending")
            else:
                _cas_status(thread_id, "firing", "pending")
                logger.debug("Thread %s nudge %s by arbiter", thread_id, verdict)

        except Exception as exc:
            logger.error("Trigger monitor error for thread %s: %s", thread_id, exc)
            _cas_status(thread_id, "firing", "pending")


# ---------------------------------------------------------------------------
# Awaiting timeout scanner
# ---------------------------------------------------------------------------

def scan_awaiting_timeouts() -> None:
    """Expire awaiting threads whose ack_timeout_at has passed (runs every 60s)."""
    now = datetime.now(timezone.utc)
    awaiting = _get_triggers("awaiting")

    for thread in awaiting:
        thread_id = thread["thread_id"]
        trigger = thread.get("trigger", {})
        ack_timeout_str = trigger.get("ack_timeout_at")
        if not ack_timeout_str:
            continue
        try:
            ack_timeout = datetime.fromisoformat(ack_timeout_str.replace("Z", "+00:00"))
            if ack_timeout.tzinfo is None:
                ack_timeout = ack_timeout.replace(tzinfo=timezone.utc)
        except Exception:
            continue

        if now < ack_timeout:
            continue

        _handle_expiry(thread_id, trigger, now)


# ---------------------------------------------------------------------------
# Shared expiry logic
# ---------------------------------------------------------------------------

def _handle_expiry(thread_id: str, trigger: dict, now: datetime, skip_followup: bool = False) -> None:
    """Mark a thread expired. Recurring threads get rescheduled silently."""
    trigger_type = trigger.get("type", "once")
    cron_expr = trigger.get("cron")
    current_status = trigger.get("ack_status", "pending")

    if trigger_type == "recurring" and cron_expr:
        try:
            next_fire = croniter(cron_expr, now).get_next(datetime).replace(tzinfo=timezone.utc)
            _cas_status(
                thread_id, current_status, "pending",
                fire_at=next_fire.isoformat(),
                ack_timeout_at=None,
            )
            logger.info("Rescheduled recurring thread %s → %s", thread_id, next_fire)
            return
        except Exception as exc:
            logger.warning("Failed to reschedule thread %s: %s", thread_id, exc)

    _cas_status(thread_id, current_status, "expired")
    logger.info("Expired thread %s (type=%s)", thread_id, trigger_type)


# ---------------------------------------------------------------------------
# Patch B — Adaptive geofence heartbeat
# ---------------------------------------------------------------------------

_GEOFENCE_HEARTBEAT_DEFAULT_SECS = 300   # 5 minutes when far from fence
_GEOFENCE_HEARTBEAT_NEAR_SECS = 30       # 30 seconds when near fence (< 500m)
_GEOFENCE_NEAR_THRESHOLD_METERS = 500


def update_geofence_heartbeat() -> None:
    """
    Patch B: scan active geofence threads and send heartbeat interval config
    to Gateway so the mobile client knows how often to report location.
    """
    settings = get_settings()
    try:
        r = httpx.get(
            f"{settings.thread_url}/triggers/pending",
            params={"trigger_type": "geofence"},
            headers=_thread_headers(),
            timeout=5.0,
        )
        r.raise_for_status()
        geofence_threads = r.json()
    except Exception as exc:
        logger.warning("Failed to fetch geofence threads: %s", exc)
        return

    if not geofence_threads:
        return

    # Default heartbeat unless we know the user is near a fence
    interval_secs = _GEOFENCE_HEARTBEAT_DEFAULT_SECS
    try:
        httpx.post(
            f"{settings.gateway_url}/api/internal/location_heartbeat",
            json={"interval_seconds": interval_secs, "active_geofences": len(geofence_threads)},
            headers={"X-Hippo-API-Key": settings.hippo_internal_key},
            timeout=5.0,
        )
        logger.debug("Sent geofence heartbeat config: %ds for %d fences", interval_secs, len(geofence_threads))
    except Exception as exc:
        logger.warning("Failed to send geofence heartbeat: %s", exc)
