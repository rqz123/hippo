import sys
import os
import json
import re
import uuid
from datetime import datetime, timezone, timedelta
from typing import Any, Optional

import pytz

_monorepo_root = os.path.join(os.path.dirname(__file__), "..", "..", "..")
if _monorepo_root not in sys.path:
    sys.path.insert(0, _monorepo_root)

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, insert, update, delete, func

from shared.auth import make_verify_token, TokenPayload
from database import engine, threads, thread_links
from models import (
    ParseRequest, ParseResponse, ParsedReminder,
    ThreadCreate, ThreadOut, ThreadUpdate, ThreadEdit,
)
from services.parser import (parse_reminder, compute_next_fire, parse_relative, parse_absolute, parse_english,
                             parse_date_only)
from services import schedule as schedule_view
from services.brain_notify import forget_threads, remember_thread

router = APIRouter()
verify_token = make_verify_token("/api/auth/login")


def _to_utc_iso(dt_str: str | None, tz_name: str = "UTC") -> str | None:
    """Normalize a possibly-local ISO datetime string to UTC for consistent storage."""
    if not dt_str:
        return None
    try:
        dt = datetime.fromisoformat(dt_str)
        if dt.tzinfo is None:
            tz = pytz.timezone(tz_name)
            dt = tz.localize(dt)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception:
        return dt_str


# ─────────────────────────────────────────────────────
# Parse: natural language → a time (used by the web "Add to Schedule").
# There is no Reminder object: a reminder is a thread with a trigger.
# ─────────────────────────────────────────────────────

@router.post("/parse", response_model=ParseResponse)
async def parse(req: ParseRequest, _: TokenPayload = Depends(verify_token)):
    try:
        result = await parse_reminder(req.input, req.timezone)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"AI parse failed: {e}")
    return ParseResponse(
        reminder=ParsedReminder(**result["reminder"]),
        confidence=result["confidence"],
        rawInterpretation=result["rawInterpretation"],
    )


# ─────────────────────────────────────────────────────
# Thread REST endpoints
# ─────────────────────────────────────────────────────

def _parse_trigger_json(row) -> dict:
    """Extract trigger JSON from a DB row, handling both str and dict."""
    t = row.get("trigger") or {}
    if isinstance(t, str):
        try:
            t = json.loads(t) if t else {}
        except Exception:
            t = {}
    return t


def _build_thread_out(row, all_rows: list, all_links: list) -> ThreadOut:
    thread_id = row["id"]
    uid = row.get("triggerSource")

    explicit_ids: set[str] = set()
    for lnk in all_links:
        if lnk["thread_id"] == thread_id:
            explicit_ids.add(lnk["linked_thread_id"])
        elif lnk["linked_thread_id"] == thread_id:
            explicit_ids.add(lnk["thread_id"])

    ents = row.get("entities") or {}
    if isinstance(ents, str):
        try:
            ents = json.loads(ents)
        except Exception:
            ents = {}

    my_ents: set[str] = set()
    for v in ents.values():
        my_ents.update(v)

    entity_related_ids: set[str] = set()
    if my_ents and uid:
        for r in all_rows:
            if r["id"] == thread_id or r.get("triggerSource") != uid:
                continue
            r_ents = r.get("entities") or {}
            if isinstance(r_ents, str):
                try:
                    r_ents = json.loads(r_ents)
                except Exception:
                    r_ents = {}
            r_all: set[str] = set()
            for v in r_ents.values():
                r_all.update(v)
            if my_ents & r_all:
                entity_related_ids.add(r["id"])

    id_to_short = {r["id"]: r.get("shortId") for r in all_rows}
    all_related = explicit_ids | entity_related_ids
    related_short_ids = sorted(
        [sid for nid in all_related if (sid := id_to_short.get(nid)) is not None]
    )

    acl_raw = row.get("acl")
    if isinstance(acl_raw, str):
        try:
            acl_raw = json.loads(acl_raw)
        except Exception:
            acl_raw = None

    return ThreadOut(
        id=thread_id,
        shortId=row.get("shortId"),
        title=row.get("title"),
        content=row["content"],
        category=row.get("category"),
        tags=row.get("tags"),
        entities=ents if any(ents.values()) else None,
        relatedIds=related_short_ids or None,
        triggerSource=uid,
        trigger=_parse_trigger_json(row) or None,
        snoozeCount=row.get("snoozeCount", 0),
        source=row.get("source"),
        priority=row.get("priority"),
        status=row["status"],
        acl=acl_raw,
        createdAt=row["createdAt"],
        updatedAt=row["updatedAt"],
    )


def _normalize_trigger(trigger: Optional[dict]) -> dict:
    """A trigger from a client: fire_at in UTC, the next time of a cron, event_at = the time."""
    t = {"type": "none", "fire_at": None, "cron": None, "location": None, "ack_status": "pending",
         "ack_timeout_at": None, **(trigger or {})}
    tz_name = t.pop("timezone", None) or _DEFAULT_TZ
    if t.get("cron"):
        t["type"] = "recurring"
        t["fire_at"] = compute_next_fire(t["cron"], tz_name)
    elif t.get("fire_at"):
        t["type"] = "once"
        t["fire_at"] = _to_utc_iso(t["fire_at"], tz_name)
        t["event_at"] = _to_utc_iso(t.get("event_at"), tz_name) or t["fire_at"]
        before = int(t.pop("remind_before_min", 0) or 0)  # "remind me 30 min before"
        if before > 0:
            event = datetime.fromisoformat(t["event_at"])
            remind = max(event - timedelta(minutes=before), datetime.now(timezone.utc) + timedelta(minutes=1))
            t["fire_at"] = min(remind, event).isoformat()
    t.pop("remind_before_min", None)
    return t


@router.get("/schedule")
async def get_schedule(days: int = 7, first: str = "today", _: TokenPayload = Depends(verify_token)):
    """The schedule: every thread with a time, from the start of `first` (today / tomorrow) for
    `days` days, sorted by time; repeating ones once per time."""
    start, end = schedule_view.day_range(_DEFAULT_TZ, first, max(1, min(days, 62)))
    with engine.connect() as conn:
        rows = conn.execute(select(threads).where(threads.c.status == "active")).mappings().all()
    return {"timezone": _DEFAULT_TZ, "start": start.isoformat(), "end": end.isoformat(),
            "entries": schedule_view.entries([dict(r) for r in rows], start, end, _DEFAULT_TZ)}


@router.post("/threads", response_model=ThreadOut)
async def create_thread(data: ThreadCreate, _: TokenPayload = Depends(verify_token)):
    now = datetime.now(timezone.utc).isoformat()
    thread_id = str(uuid.uuid4())
    uid = data.triggerSource
    next_short_id: Optional[int] = None
    if uid:
        with engine.connect() as conn:
            max_sid = conn.execute(
                select(func.max(threads.c.shortId)).where(threads.c.triggerSource == uid)
            ).scalar()
        next_short_id = (max_sid or 0) + 1
    trigger = _normalize_trigger(data.trigger)
    acl = data.acl or {"tier": "shared", "created_by": uid, "visible_to": []}
    if not acl.get("created_by"):
        acl["created_by"] = uid
    row = {
        "id": thread_id,
        "shortId": next_short_id,
        "title": data.title,
        "content": data.content,
        "category": data.category or "life",
        "tags": data.tags,
        "entities": None,
        "triggerSource": uid,
        "trigger": json.dumps(trigger),
        "acl": json.dumps(acl),
        "snoozeCount": 0,
        "source": getattr(data, "source", None) or "web",
        "priority": getattr(data, "priority", None),
        "status": "active",
        "createdAt": now,
        "updatedAt": now,
    }
    with engine.connect() as conn:
        conn.execute(insert(threads).values(**row))
        conn.commit()
    out = {**row, "trigger": trigger, "acl": acl}
    return ThreadOut(**{k: v for k, v in out.items() if k in ThreadOut.model_fields})


@router.get("/threads", response_model=list[ThreadOut])
async def list_threads_endpoint(
    status: Optional[str] = None,
    _: TokenPayload = Depends(verify_token),
):
    with engine.connect() as conn:
        all_rows = conn.execute(select(threads).order_by(threads.c.createdAt.desc())).mappings().all()
        all_lnks = conn.execute(select(thread_links)).mappings().all()
    result = [_build_thread_out(r, all_rows, all_lnks) for r in all_rows]
    if status:
        result = [n for n in result if n.status == status]
    return result


@router.patch("/threads/{thread_id}", response_model=ThreadOut)
async def edit_thread(thread_id: str, data: ThreadEdit, _: TokenPayload = Depends(verify_token)):
    """Correct a thread's title, text or people. A note without a time that now names one goes
    on the schedule, as when it was written. Brain re-reads the new text."""
    with engine.connect() as conn:
        row = conn.execute(select(threads).where(threads.c.id == thread_id)).mappings().first()
        if row is None:
            raise HTTPException(status_code=404, detail="Thread not found")
        values: dict[str, Any] = {"updatedAt": datetime.now(timezone.utc).isoformat()}
        if data.title is not None:
            values["title"] = data.title.strip()[:120] or None
        if data.content is not None:
            if not data.content.strip():
                raise HTTPException(status_code=422, detail="The text cannot be empty")
            values["content"] = data.content.strip()
            trigger = _parse_trigger_json(row)
            if (trigger.get("type") or "none") == "none":
                event_at = note_event_time(values["content"])
                if event_at:
                    remind = max(event_at - NOTE_REMIND_BEFORE, datetime.now(timezone.utc) + timedelta(minutes=1))
                    trigger.update(type="once", fire_at=remind.isoformat(), event_at=event_at.isoformat(),
                                   ack_status="pending")
                elif (all_day := note_all_day(values["content"])):
                    trigger.update(type="once", all_day=True, event_at=all_day[0].isoformat(),
                                   fire_at=all_day[1].isoformat() if all_day[1] else None, ack_status="pending")
                values["trigger"] = json.dumps(trigger)
        if data.people is not None:
            ents = schedule_view._json(schedule_view._json(row.get("entities"), {}), {}) or {}
            ents = {"people": [], "places": [], "orgs": [], **(ents if isinstance(ents, dict) else {})}
            ents["people"] = [p.strip() for p in data.people if p.strip()]
            values["entities"] = json.dumps(ents)
        conn.execute(update(threads).where(threads.c.id == thread_id).values(**values))
        conn.commit()
        all_rows = conn.execute(select(threads)).mappings().all()
        all_lnks = conn.execute(select(thread_links)).mappings().all()
        row = conn.execute(select(threads).where(threads.c.id == thread_id)).mappings().first()
    remember_thread(dict(row))
    return _build_thread_out(row, all_rows, all_lnks)


@router.delete("/threads/{thread_id}", status_code=204)
async def delete_thread(thread_id: str, _: TokenPayload = Depends(verify_token)):
    with engine.connect() as conn:
        row = conn.execute(select(threads).where(threads.c.id == thread_id)).mappings().first()
        if row is None:
            raise HTTPException(status_code=404, detail="Thread not found")
        _delete_threads(conn, [thread_id])
        conn.commit()
    forget_threads([thread_id], row.get("familyId"))


class SnoozeTriggerRequest(BaseModel):
    minutes: int = 30


@router.post("/threads/{thread_id}/snooze")
async def snooze_thread_endpoint(
    thread_id: str,
    data: SnoozeTriggerRequest,
    _: TokenPayload = Depends(verify_token),
):
    with engine.connect() as conn:
        row = conn.execute(select(threads).where(threads.c.id == thread_id)).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    t = _parse_trigger_json(row)
    if not t or t.get("type") == "none":
        raise HTTPException(status_code=400, detail="Thread has no trigger")
    if data.minutes <= 0:
        raise HTTPException(status_code=422, detail="minutes must be a positive integer")
    if t.get("ack_status") not in ("pending", "awaiting"):
        raise HTTPException(status_code=409, detail=f"Cannot snooze a trigger with status '{t.get('ack_status')}'")
    now_dt = datetime.now(timezone.utc)
    new_fire_at = (now_dt + timedelta(minutes=data.minutes)).isoformat()
    updated_trigger = {**t, "fire_at": new_fire_at, "ack_status": "pending"}
    snooze_count = int(row.get("snoozeCount") or 0)
    with engine.connect() as conn:
        conn.execute(
            update(threads).where(threads.c.id == thread_id).values(
                trigger=json.dumps(updated_trigger),
                snoozeCount=snooze_count + 1,
                updatedAt=now_dt.isoformat(),
            )
        )
        conn.commit()
    return {"ok": True, "fire_at": new_fire_at}


@router.post("/threads/{thread_id}/dismiss")
async def dismiss_thread_endpoint(
    thread_id: str,
    _: TokenPayload = Depends(verify_token),
):
    with engine.connect() as conn:
        row = conn.execute(select(threads).where(threads.c.id == thread_id)).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    t = _parse_trigger_json(row)
    if not t or t.get("type") == "none":
        raise HTTPException(status_code=400, detail="Thread has no trigger")
    if t.get("ack_status") not in ("pending", "awaiting"):
        raise HTTPException(status_code=409, detail=f"Cannot dismiss a trigger with status '{t.get('ack_status')}'")
    updated_trigger = {**t, "ack_status": "dismissed"}
    now = datetime.now(timezone.utc).isoformat()
    with engine.connect() as conn:
        conn.execute(
            update(threads).where(threads.c.id == thread_id).values(
                trigger=json.dumps(updated_trigger),
                status="sleeping",
                updatedAt=now,
            )
        )
        conn.commit()
    return {"ok": True}


# ─────────────────────────────────────────────────────
# Brain-facing endpoints (API-key auth, not JWT)
# ─────────────────────────────────────────────────────

class TriggerStatusUpdate(BaseModel):
    expected_status: str        # CAS: only update if current ack_status matches this
    new_status: str             # target ack_status
    ack_timeout_at: Optional[str] = None   # set when transitioning to awaiting
    fire_at: Optional[str] = None          # set when rescheduling recurring


def _thread_trigger_summary(r, t: dict) -> dict:
    acl_raw = r.get("acl")
    if isinstance(acl_raw, str):
        try:
            acl_raw = json.loads(acl_raw)
        except Exception:
            acl_raw = {}
    acl_tier = (acl_raw or {}).get("tier", "shared")
    return {
        "thread_id": r["id"],
        "short_id": r.get("shortId"),
        "title": r.get("title"),
        "content": r["content"],
        "category": r.get("category"),
        "trigger_source": r.get("triggerSource"),
        "trigger": t,
        "family_id": r.get("familyId"),
        "acl_tier": acl_tier,
    }


# API key auth used by Brain-facing endpoints (defined here so it's available before first use)
_HIPPO_API_KEY = (
    os.environ.get("THREAD_API_KEY", "")
    or os.environ.get("NUDGE_API_KEY", "")
    or os.environ.get("HIPPO_API_KEY", "")
)
_DEFAULT_TZ = (
    os.environ.get("THREAD_DEFAULT_TIMEZONE", "")
    or os.environ.get("NUDGE_DEFAULT_TIMEZONE", "America/Los_Angeles")
)


NOTE_REMIND_BEFORE = timedelta(minutes=30)
# A day named in the text. Without one, a time already past today means the note is about today
# ("met John at 3pm"): the parsers would roll it to tomorrow, which is not a plan.
_DAY_WORD = re.compile(
    r"today|tonight|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday|next\s+week|"
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d|"
    r"今天|今晚|明天|明早|明晚|后天|周[一二三四五六日天1-7]|星期|礼拜|\d+\s*[月号日]", re.IGNORECASE)


def note_event_time(content: str, now: Optional[datetime] = None) -> Optional[datetime]:
    """The exact future time a note talks about ("lunch with Anna at 12pm tomorrow"), or None.
    Rules only; a day part without an hour ("tomorrow morning") and repeating times don't count."""
    tz = pytz.timezone(_DEFAULT_TZ)
    now = now or datetime.now(tz)
    for parse in (parse_relative, parse_absolute, parse_english):
        found = parse(content, now)
        if found:
            break
    else:
        return None
    if found.get("type") != "once" or not found.get("fireAt"):
        return None
    at = datetime.fromisoformat(str(found["fireAt"]).replace("Z", "+00:00"))
    if at <= now:
        return None
    if not _DAY_WORD.search(content) and at.astimezone(tz).date() != now.astimezone(tz).date():
        return None
    return at


ALL_DAY_REMIND_HOUR = 20  # an all-day plan is reminded the evening before, 8 pm (Richard, 2026-12-01)


def note_all_day(content: str, now: Optional[datetime] = None) -> Optional[tuple[datetime, Optional[datetime]]]:
    """A note that names a day but no time ("Anna下周四从北京回来"): (start of that day, reminder time)
    in UTC. Reminder: the evening before at 8 pm, else 8 am that day, else none (already past)."""
    tz = pytz.timezone(_DEFAULT_TZ)
    now = (now or datetime.now(tz)).astimezone(tz)
    day = parse_date_only(content, now)
    if day is None or day < now.date():
        return None
    start = tz.localize(datetime(day.year, day.month, day.day))
    eve = day - timedelta(days=1)
    remind = None
    for when in (tz.localize(datetime(eve.year, eve.month, eve.day, ALL_DAY_REMIND_HOUR)),
                 tz.localize(datetime(day.year, day.month, day.day, 8))):
        if when > now:
            remind = when
            break
    return start.astimezone(timezone.utc), remind.astimezone(timezone.utc) if remind else None


def _verify_hippo_key(x_hippo_api_key: str | None = Header(default=None)) -> None:
    if not _HIPPO_API_KEY or x_hippo_api_key != _HIPPO_API_KEY:
        raise HTTPException(status_code=401, detail="Invalid Hippo API key")


@router.get("/triggers/pending", dependencies=[Depends(_verify_hippo_key)])
async def get_pending_triggers(lookahead_minutes: int = 5):
    """Return threads whose trigger fire_at is within the next N minutes (Brain polling)."""
    now = datetime.now(timezone.utc)
    cutoff = (now + timedelta(minutes=lookahead_minutes)).isoformat()
    with engine.connect() as conn:
        rows = conn.execute(
            select(threads).where(
                threads.c.trigger.isnot(None),
                threads.c.status == "active",
            )
        ).mappings().all()

    results = []
    for r in rows:
        t = _parse_trigger_json(r)
        if not t or t.get("type") == "none":
            continue
        if t.get("ack_status") != "pending" or not t.get("fire_at"):
            continue
        if t["fire_at"] <= cutoff:
            results.append(_thread_trigger_summary(r, t))
    return results


@router.get("/triggers/awaiting", dependencies=[Depends(_verify_hippo_key)])
async def get_awaiting_triggers():
    """Return threads in awaiting state (Brain polls to detect ack timeouts)."""
    with engine.connect() as conn:
        rows = conn.execute(
            select(threads).where(
                threads.c.trigger.isnot(None),
                threads.c.status == "active",
            )
        ).mappings().all()

    results = []
    for r in rows:
        t = _parse_trigger_json(r)
        if not t or t.get("type") == "none":
            continue
        if t.get("ack_status") == "awaiting":
            results.append(_thread_trigger_summary(r, t))
    return results


@router.patch("/threads/{thread_id}/trigger-status", dependencies=[Depends(_verify_hippo_key)])
async def update_trigger_status(thread_id: str, data: TriggerStatusUpdate):
    """Atomic CAS update of trigger.ack_status. Returns 409 if current status does not match expected."""
    now = datetime.now(timezone.utc).isoformat()
    with engine.connect() as conn:
        row = conn.execute(select(threads).where(threads.c.id == thread_id)).mappings().first()
        if row is None:
            raise HTTPException(status_code=404, detail="Thread not found")

        current_trigger = _parse_trigger_json(row)
        current_status = current_trigger.get("ack_status", "pending")

        if current_status != data.expected_status:
            raise HTTPException(
                status_code=409,
                detail=f"CAS conflict: expected {data.expected_status!r} but found {current_status!r}",
            )

        current_trigger["ack_status"] = data.new_status
        if data.ack_timeout_at is not None:
            current_trigger["ack_timeout_at"] = data.ack_timeout_at
        if data.fire_at is not None:
            current_trigger["fire_at"] = data.fire_at

        conn.execute(
            update(threads)
            .where(threads.c.id == thread_id)
            .values(trigger=json.dumps(current_trigger), updatedAt=now)
        )
        conn.commit()

    return {"thread_id": thread_id, "ack_status": data.new_status}


@router.get("/hippo/threads", dependencies=[Depends(_verify_hippo_key)])
async def list_hippo_threads(user_id: str):
    """Return active threads for a given user_id. Brain uses this for proactive nudge scanning."""
    with engine.connect() as conn:
        rows = conn.execute(
            select(threads).where(
                threads.c.triggerSource == user_id,
                threads.c.status == "active",
            )
        ).mappings().all()
    return [
        {
            "id": r["id"],
            "title": r.get("title"),
            "content": r.get("content", ""),
            "createdAt": r.get("createdAt"),
            "updatedAt": r.get("updatedAt"),
        }
        for r in rows
    ]


# ─────────────────────────────────────────────────────
# ASI (Hippo Service Interface) endpoints
# ─────────────────────────────────────────────────────

def _delete_threads(conn, ids: list[str]) -> None:
    """Delete threads and their links (Brain is told separately: forget_threads)."""
    conn.execute(delete(thread_links).where(
        thread_links.c.thread_id.in_(ids) | thread_links.c.linked_thread_id.in_(ids)))
    conn.execute(delete(threads).where(threads.c.id.in_(ids)))


@router.get("/hippo/thread-ids", dependencies=[Depends(_verify_hippo_key)])
async def all_thread_ids():
    """Every thread id that exists: Brain forgets the memory of any other."""
    with engine.connect() as conn:
        return {"ids": [r[0] for r in conn.execute(select(threads.c.id))]}


def _next_short_id(conn, uid: str) -> int:
    max_sid = conn.execute(
        select(func.max(threads.c.shortId)).where(threads.c.triggerSource == uid)
    ).scalar()
    return (max_sid or 0) + 1


@router.delete("/hippo/admin/clear", status_code=204, dependencies=[Depends(_verify_hippo_key)])
async def admin_clear_threads():
    """Clear all threads (dev/test only)."""
    with engine.connect() as conn:
        ids = [r[0] for r in conn.execute(select(threads.c.id))]
        conn.execute(delete(thread_links))
        conn.execute(delete(threads))
        conn.commit()
    forget_threads(ids)


class HippoExecuteRequest(BaseModel):
    request_id: str
    user_id: str                       # Hippo user id (usr_...)
    family_id: Optional[str] = None
    source: str = "telegram"           # telegram | voice | web
    intent: str
    entities: dict[str, Any] = {}
    session: dict = {}
    timestamp: str = ""


class HippoExecuteResponse(BaseModel):
    request_id: str
    status: str
    message: str = ""
    data: Optional[Any] = None
    error_code: Optional[str] = None
    quick_replies: list[str] = []


@router.get("/health")
def health():
    return {"service": "thread", "status": "ok", "version": "1.0.0"}


@router.get("/hippo/capabilities", dependencies=[Depends(_verify_hippo_key)])
def capabilities():
    return {
        "service": "thread",
        "display_name": "Thread Skill",
        "capabilities": [
            {
                "intent": "add_reminder",
                "description": "Add a reminder (creates a Thread with trigger)",
                "required_entities": [{"name": "title", "type": "string", "prompt": "What should I remind you about?"}],
                "optional_entities": [{"name": "date", "type": "date", "prompt": "When should I remind you?"}],
            },
            {"intent": "list_reminders", "description": "List active reminders"},
            {"intent": "get_schedule", "description": "View today's schedule"},
            {"intent": "cancel_reminder", "description": "Cancel a reminder by number or name"},
            {"intent": "acknowledge_reminder", "description": "Acknowledge a waiting reminder"},
            {"intent": "snooze_thread", "description": "Delay a reminder by N minutes"},
            {"intent": "dismiss_thread", "description": "Permanently dismiss a reminder"},
            {"intent": "add_thread", "description": "Save a thread or memory"},
            {"intent": "list_threads", "description": "List recent threads"},
            {"intent": "search_threads", "description": "Search threads by topic"},
            {"intent": "thread_get", "description": "Get a thread by number"},
            {"intent": "thread_delete", "description": "Delete a thread by number"},
            {"intent": "thread_link", "description": "Link two threads"},
            {"intent": "thread_unlink", "description": "Unlink two threads"},
            {"intent": "thread_links", "description": "List all links for a thread"},
        ],
    }


def _fmt_local(iso: str) -> str:
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        local = dt.astimezone(pytz.timezone(_DEFAULT_TZ))
        return local.strftime("%-m/%-d at %-I:%M %p %Z")
    except Exception:
        return iso


@router.post("/hippo/execute", response_model=HippoExecuteResponse, dependencies=[Depends(_verify_hippo_key)])
async def hippo_execute(req: HippoExecuteRequest):

    # ── list_reminders ────────────────────────────────────────────────
    if req.intent == "list_reminders":
        uid = req.user_id
        with engine.connect() as conn:
            rows = conn.execute(
                select(threads).where(
                    threads.c.triggerSource == uid,
                    threads.c.trigger.isnot(None),
                    threads.c.status == "active",
                )
            ).mappings().all()
        due = []
        for r in rows:
            t = _parse_trigger_json(r)
            if not t or t.get("type") == "none":
                continue
            if t.get("ack_status") in ("dismissed", "acknowledged", "expired"):
                continue
            due.append((r, t))
        due.sort(key=lambda x: x[1].get("fire_at") or "")
        if not due:
            return HippoExecuteResponse(
                request_id=req.request_id, status="success",
                message="Nothing coming up.",
            )
        lines = []
        for r, t in due:
            fire = _fmt_local(t["fire_at"]) if t.get("fire_at") else "TBD"
            title = r.get("title") or r.get("content", "")[:40]
            lines.append(f"#{r.get('shortId')}: {title} @ {fire}")
        lines.append('\nTo cancel, say "cancel reminder #N"')
        return HippoExecuteResponse(
            request_id=req.request_id, status="success",
            message="Coming up:\n" + "\n".join(lines),
        )

    # ── get_schedule: the time view of the user's threads ─────────────
    if req.intent == "get_schedule":
        when = str(req.entities.get("date") or "today").lower()
        week = when in ("week", "this_week", "this week")
        first = "today" if week else when if when in ("today", "tomorrow", "yesterday") else "today"
        start, end = schedule_view.day_range(_DEFAULT_TZ, first, 7 if week else 1)
        with engine.connect() as conn:
            rows = conn.execute(
                select(threads).where(threads.c.triggerSource == req.user_id, threads.c.status == "active")
            ).mappings().all()
        items = schedule_view.entries([dict(r) for r in rows], start, end, _DEFAULT_TZ)
        tz = pytz.timezone(_DEFAULT_TZ)
        first_day = start.astimezone(tz)
        label = "this week" if week else f"{first} ({first_day:%-m/%-d})"
        if not items:
            return HippoExecuteResponse(
                request_id=req.request_id, status="success",
                message=f"Nothing on your schedule for {label}.",
            )
        lines, day = [], None
        for e in items:
            at = datetime.fromisoformat(e["at"]).astimezone(tz)
            if week and at.date() != day:
                day = at.date()
                lines.append(f"\n{at:%a %-m/%-d}")
            line = f"{'All day' if e.get('all_day') else format(at, '%-I:%M %p')}  #{e['shortId']} {e['title']}"
            if e.get("remind_at") and e["remind_at"] != e["at"]:
                line += f" (remind {datetime.fromisoformat(e['remind_at']).astimezone(tz):%-I:%M %p})"
            if e["recurring"]:
                line += " 🔁"
            lines.append(line)
        head = "This week" if week else f"{first.capitalize()} ({first_day:%a %-m/%-d})"
        return HippoExecuteResponse(
            request_id=req.request_id, status="success",
            message=f"{head}:\n" + "\n".join(lines).strip("\n"),
        )

    # ── cancel_reminder ──────────────────────────────────────────────
    if req.intent == "cancel_reminder":
        ref = (req.entities.get("ref") or req.entities.get("title") or "").strip()
        if not ref:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="INSUFFICIENT_DATA",
                message='Which reminder should I cancel? Say the number, e.g. "cancel reminder 1".',
            )
        uid = req.user_id
        with engine.connect() as conn:
            user_rows = conn.execute(
                select(threads).where(
                    threads.c.triggerSource == uid,
                    threads.c.status == "active",
                    threads.c.trigger.isnot(None),
                ).order_by(threads.c.createdAt)
            ).mappings().all()
        matched_row = None
        matched_trigger = None
        ref_lower = ref.lower().lstrip("#")
        # If ref ends in digits (e.g. "提醒1", "reminder3"), extract as shortId candidate
        _m_sid = re.search(r'(\d+)$', ref_lower)
        ref_as_sid = _m_sid.group(1) if _m_sid else ref_lower
        # Word set for partial name matching (e.g. "meeting" matches "meet friends")
        ref_words = set(re.findall(r'\w+', ref_lower))
        for row in user_rows:
            t = _parse_trigger_json(row)
            if not t or t.get("type") == "none":
                continue
            if t.get("ack_status") in ("dismissed", "acknowledged"):
                continue
            sid = str(row.get("shortId") or "")
            title = (row.get("title") or row.get("content", ""))[:80].lower()
            title_words = set(re.findall(r'\w+', title))
            if (ref_as_sid == sid
                    or ref_lower in title
                    or (len(ref_words) >= 1 and ref_words & title_words)):
                matched_row = row
                matched_trigger = t
                break
        if matched_row is None:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                message=f'I couldn\'t find a reminder matching "{ref}". Say "list reminders" to see yours.',
            )
        now = datetime.now(timezone.utc).isoformat()
        updated_trigger = {**matched_trigger, "ack_status": "dismissed"}
        new_status = "sleeping" if matched_trigger.get("type") == "once" else "active"
        with engine.connect() as conn:
            conn.execute(
                update(threads).where(threads.c.id == matched_row["id"]).values(
                    trigger=json.dumps(updated_trigger), status=new_status, updatedAt=now,
                )
            )
            conn.commit()
        title = matched_row.get("title") or matched_row.get("content", "")[:40]
        return HippoExecuteResponse(
            request_id=req.request_id, status="success",
            message=f"Cancelled Thread #{matched_row.get('shortId')}: {title}",
        )

    # ── add_reminder ─────────────────────────────────────────────────
    if req.intent == "add_reminder":
        # text = the whole message: the time rules read it as it was said, not the title
        # a model extracted (a small local model drops "明天下午2点" from "开会").
        text = str(req.entities.get("text") or "").strip()
        title = str(req.entities.get("title") or "").strip() or text
        if not title:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="INSUFFICIENT_DATA",
                message="Please tell me what to remind you about, e.g.: remind me to call John tomorrow",
            )
        # time_hint carries the raw follow-up text (e.g. "tomorrow at noon")
        # so the parser sees the full phrase, not just the extracted date keyword.
        time_hint = str(req.entities.get("time_hint") or "").strip()
        date_hint = str(req.entities.get("date") or "").strip()
        if time_hint and time_hint.lower() not in title.lower():
            parse_input = f"{title} {time_hint}"
        elif text:
            parse_input = text
        elif date_hint and date_hint.lower() not in title.lower():
            parse_input = f"{title} {date_hint}"
        else:
            parse_input = title
        try:
            result = await parse_reminder(parse_input, _DEFAULT_TZ)
        except Exception:
            result = {
                "reminder": {"title": title, "type": "once", "fireAt": None, "cronExpression": None,
                             "timezone": _DEFAULT_TZ, "triggerSource": "hippo", "triggerCondition": None, "body": title},
                "confidence": 0.5, "rawInterpretation": title,
            }
        parsed = result["reminder"]
        fire_at = parsed.get("fireAt")
        cron = parsed.get("cronExpression")
        if not fire_at and not cron:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="INSUFFICIENT_DATA",
                message='When should I remind you? Please include a time, e.g. "tomorrow at 9am" or "every Monday at 8am".',
            )
        uid = req.user_id
        now = datetime.now(timezone.utc).isoformat()
        tz_name = parsed.get("timezone", _DEFAULT_TZ)
        fire_at_utc = _to_utc_iso(fire_at, tz_name)
        next_fire = compute_next_fire(cron, tz_name) if cron else fire_at_utc
        trigger_type = "recurring" if cron else "once"
        trigger = {
            "type": trigger_type, "fire_at": next_fire, "cron": cron,
            "event_at": None if cron else next_fire,  # "remind me at 9" = it happens at 9
            "location": None, "ack_status": "pending", "ack_timeout_at": None,
        }
        thread_title = parsed.get("title", title)
        acl_reminder = {"tier": "shared", "created_by": uid, "visible_to": []}
        with engine.connect() as conn:
            next_sid = _next_short_id(conn, uid)
            thread_id = str(uuid.uuid4())
            conn.execute(insert(threads).values(
                id=thread_id, shortId=next_sid,
                title=thread_title, content=thread_title,
                category="routine", trigger=json.dumps(trigger),
                acl=json.dumps(acl_reminder),
                snoozeCount=0, source=req.source,
                triggerSource=uid, familyId=req.family_id, status="active",
                createdAt=now, updatedAt=now,
            ))
            conn.commit()
        if next_fire:
            fire_display = _fmt_local(next_fire)
        elif cron:
            fire_display = f"recurring ({cron})"
        else:
            fire_display = "TBD"
        return HippoExecuteResponse(
            request_id=req.request_id, status="success",
            message=f"Thread #{next_sid} set: {thread_title}\nAt: {fire_display}",
            data={
                "thread_id": thread_id,
                "short_id": next_sid,
                "category": "routine",
                "trigger": trigger,
                "trigger_type": trigger_type,
                "acl_tier": acl_reminder["tier"],
            },
        )

    # ── acknowledge_reminder ─────────────────────────────────────────
    if req.intent == "acknowledge_reminder":
        uid = req.user_id
        with engine.connect() as conn:
            all_active = conn.execute(
                select(threads).where(
                    threads.c.triggerSource == uid,
                    threads.c.status == "active",
                    threads.c.trigger.isnot(None),
                )
            ).mappings().all()
        awaiting = [(r, t) for r in all_active if (t := _parse_trigger_json(r)) and t.get("ack_status") == "awaiting"]
        only_sid = str(req.entities.get("short_id") or "").strip().lstrip("#")
        if only_sid.isdigit():
            awaiting = [(r, t) for r, t in awaiting if r.get("shortId") == int(only_sid)]
        if not awaiting:
            return HippoExecuteResponse(
                request_id=req.request_id, status="success",
                message="No reminders are waiting for confirmation.",
            )
        now = datetime.now(timezone.utc).isoformat()
        confirmed = []
        for row, t in awaiting:
            cron = t.get("cron")
            if cron:
                next_fire = compute_next_fire(cron, _DEFAULT_TZ)
                updated_trigger = {**t, "ack_status": "pending", "fire_at": next_fire}
                new_status = "active"
            else:
                updated_trigger = {**t, "ack_status": "acknowledged"}
                new_status = "sleeping"
            with engine.connect() as conn:
                conn.execute(
                    update(threads).where(threads.c.id == row["id"]).values(
                        trigger=json.dumps(updated_trigger), status=new_status, updatedAt=now,
                    )
                )
                conn.commit()
            title = row.get("title") or row.get("content", "")[:40]
            confirmed.append(f"#{row.get('shortId')}: {title}")
        return HippoExecuteResponse(
            request_id=req.request_id, status="success",
            message="✓ Got it! Confirmed:\n" + "\n".join(confirmed),
        )

    # ── snooze_thread ────────────────────────────────────────────────
    if req.intent == "snooze_thread":
        uid = req.user_id
        ref = str(req.entities.get("short_id") or req.entities.get("ref") or "").strip().lstrip("#")
        delay_minutes = int(req.entities.get("delay_minutes") or 30)
        with engine.connect() as conn:
            user_rows = conn.execute(
                select(threads).where(
                    threads.c.triggerSource == uid,
                    threads.c.status == "active",
                    threads.c.trigger.isnot(None),
                )
            ).mappings().all()
        matched_row = None
        matched_trigger = None
        for row in user_rows:
            t = _parse_trigger_json(row)
            if not t or t.get("type") == "none":
                continue
            sid = str(row.get("shortId") or "")
            if ref and ref == sid:
                matched_row = row
                matched_trigger = t
                break
            if not matched_row and t.get("ack_status") == "awaiting":
                matched_row = row
                matched_trigger = t
        if matched_row is None:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                message="No reminder found to snooze. Say 'list reminders' to see yours.",
            )
        now_dt = datetime.now(timezone.utc)
        new_fire_at = (now_dt + timedelta(minutes=delay_minutes)).isoformat()
        updated_trigger = {**matched_trigger, "fire_at": new_fire_at, "ack_status": "pending"}
        current_snooze = int(matched_row.get("snoozeCount") or 0)
        with engine.connect() as conn:
            conn.execute(
                update(threads).where(threads.c.id == matched_row["id"]).values(
                    trigger=json.dumps(updated_trigger),
                    snoozeCount=current_snooze + 1,
                    updatedAt=now_dt.isoformat(),
                )
            )
            conn.commit()
        title = matched_row.get("title") or matched_row.get("content", "")[:40]
        return HippoExecuteResponse(
            request_id=req.request_id, status="success",
            message=f"Snoozed! Thread #{matched_row.get('shortId')} will remind you in {delay_minutes} minutes.",
        )

    # ── dismiss_thread ───────────────────────────────────────────────
    if req.intent == "dismiss_thread":
        uid = req.user_id
        ref = str(req.entities.get("short_id") or req.entities.get("ref") or "").strip().lstrip("#")
        with engine.connect() as conn:
            user_rows = conn.execute(
                select(threads).where(
                    threads.c.triggerSource == uid,
                    threads.c.status == "active",
                    threads.c.trigger.isnot(None),
                )
            ).mappings().all()
        matched_row = None
        matched_trigger = None
        for row in user_rows:
            t = _parse_trigger_json(row)
            if not t or t.get("type") == "none":
                continue
            sid = str(row.get("shortId") or "")
            if ref and ref == sid:
                matched_row = row
                matched_trigger = t
                break
            if not matched_row and t.get("ack_status") == "awaiting":
                matched_row = row
                matched_trigger = t
        if matched_row is None:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                message="No reminder found to dismiss.",
            )
        now = datetime.now(timezone.utc).isoformat()
        updated_trigger = {**matched_trigger, "ack_status": "dismissed"}
        with engine.connect() as conn:
            conn.execute(
                update(threads).where(threads.c.id == matched_row["id"]).values(
                    trigger=json.dumps(updated_trigger), status="sleeping", updatedAt=now,
                )
            )
            conn.commit()
        title = matched_row.get("title") or matched_row.get("content", "")[:40]
        return HippoExecuteResponse(
            request_id=req.request_id, status="success",
            message=f"Got it — Thread #{matched_row.get('shortId')} won't bother you again.",
        )

    # ── add_thread ───────────────────────────────────────────────────
    if req.intent == "add_thread":
        content = (req.entities.get("content") or "").strip()
        if not content:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="INSUFFICIENT_DATA",
                message="What would you like to save as a thread?",
            )
        uid = req.user_id
        thread_entities: dict = {"people": [], "places": [], "orgs": []}
        thread_title = ""
        category = "life"
        intent_vector: dict = {"urgency": 0.5, "social_bond": 0.5, "goal_alignment": 0.5}
        # One model call for title, category, names and the intent scores (the local model
        # takes ~10 s a call, so two calls were too slow).
        try:
            from services.parser import get_client
            ent_resp = await get_client().chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {
                        "role": "system",
                        "content": (
                            'Analyze this thread. Return JSON with:\n'
                            '- "title": very brief title in the language of the thread (max 8 words or 10 Chinese chars, no quotes)\n'
                            '- "category": one of "pro" (work/professional), "life" (daily life/health/family), '
                            '"emo" (emotions/relationships), "routine" (habits/recurring tasks)\n'
                            '- "people": array of person names explicitly mentioned\n'
                            '- "places": array of places explicitly mentioned\n'
                            '- "orgs": array of organizations explicitly mentioned\n'
                            '- "urgency": 0.0-1.0, how time-sensitive\n'
                            '- "social_bond": 0.0-1.0, how much it relates to relationships\n'
                            '- "goal_alignment": 0.0-1.0, alignment with long-term family goals; default 0.5\n'
                            'Example: {"title": "Dr. Wang check-up, blood pressure normal", "category": "life", '
                            '"people": ["Dr. Wang"], "places": [], "orgs": [], '
                            '"urgency": 0.3, "social_bond": 0.4, "goal_alignment": 0.6}'
                        ),
                    },
                    {"role": "user", "content": content},
                ],
                response_format={"type": "json_object"},
                max_tokens=200,
                timeout=10.0,
            )
            extracted = json.loads(ent_resp.choices[0].message.content)

            def _names(v):
                return [str(x) for x in v if isinstance(x, (str, int))] if isinstance(v, list) else []

            thread_entities = {k: _names(extracted.get(k)) for k in ("people", "places", "orgs")}
            thread_title = str(extracted.get("title") or "").strip()
            raw_cat = str(extracted.get("category") or "life").lower()
            if raw_cat in ("pro", "life", "emo", "routine"):
                category = raw_cat
            for k in intent_vector:
                try:
                    intent_vector[k] = max(0.0, min(1.0, float(extracted.get(k, 0.5))))
                except (TypeError, ValueError):
                    pass
        except Exception:
            pass

        now = datetime.now(timezone.utc).isoformat()
        thread_id = str(uuid.uuid4())
        trigger = {"type": "none", "fire_at": None, "cron": None, "location": None, "ack_status": "pending", "ack_timeout_at": None}
        # A note with an exact future time is a plan: remind 30 minutes before (Richard, 2026-12-01).
        event_at = note_event_time(content)
        remind_at = None
        if event_at:
            remind_at = max(event_at - NOTE_REMIND_BEFORE, datetime.now(timezone.utc) + timedelta(minutes=1))
            trigger.update(type="once", fire_at=remind_at.astimezone(timezone.utc).isoformat(),
                           event_at=event_at.astimezone(timezone.utc).isoformat())
        elif (all_day := note_all_day(content)):
            day_start, remind_at = all_day
            trigger.update(type="once", all_day=True, event_at=day_start.isoformat(),
                           fire_at=remind_at.isoformat() if remind_at else None)
        acl = {"tier": "shared", "created_by": uid, "visible_to": []}
        with engine.connect() as conn:
            next_sid = _next_short_id(conn, uid)
            conn.execute(insert(threads).values(
                id=thread_id, shortId=next_sid,
                title=thread_title or None, content=content,
                category=category, tags=None,
                entities=json.dumps(thread_entities),
                triggerSource=uid, familyId=req.family_id,
                trigger=json.dumps(trigger),
                acl=json.dumps(acl),
                snoozeCount=0, source=req.source,
                status="active", createdAt=now, updatedAt=now,
            ))
            conn.commit()

        preview = content[:50] + ("…" if len(content) > 50 else "")
        reply = f"✏️ Thread #{next_sid}: {preview}"
        if trigger.get("all_day"):
            day = datetime.fromisoformat(trigger["event_at"]).astimezone(pytz.timezone(_DEFAULT_TZ))
            reply += f"\n📅 On your schedule: {day:%a %-m/%-d} (all day)."
            if remind_at:
                reply += f" I'll remind you {_fmt_local(trigger['fire_at'])}."
        elif remind_at:
            reply += f"\n⏰ I'll remind you at {_fmt_local(trigger['fire_at'])} (30 min before)."

        all_ents = (
            thread_entities.get("people", []) +
            thread_entities.get("places", []) +
            thread_entities.get("orgs", [])
        )
        if all_ents:
            with engine.connect() as conn:
                past_rows = conn.execute(
                    select(threads)
                    .where(
                        threads.c.status == "active",
                        threads.c.triggerSource == uid,
                        threads.c.id != thread_id,
                    )
                    .order_by(threads.c.createdAt.desc())
                    .limit(30)
                ).mappings().all()
            related = []
            for r in past_rows:
                r_ents = r.get("entities") or {}
                if isinstance(r_ents, str):
                    try:
                        r_ents = json.loads(r_ents)
                    except Exception:
                        r_ents = {}
                r_all = r_ents.get("people", []) + r_ents.get("places", []) + r_ents.get("orgs", [])
                if any(e in r_all for e in all_ents):
                    related.append(r)
                    if len(related) >= 3:
                        break
            if related:
                entity_label = all_ents[0]
                for e in all_ents:
                    for r in related:
                        r_ents = r.get("entities") or {}
                        if isinstance(r_ents, str):
                            try:
                                r_ents = json.loads(r_ents)
                            except Exception:
                                r_ents = {}
                        if e in (r_ents.get("people", []) + r_ents.get("places", []) + r_ents.get("orgs", [])):
                            entity_label = e
                            break
                tz_local = pytz.timezone(_DEFAULT_TZ)
                history_lines = []
                for r in related:
                    try:
                        dt = datetime.fromisoformat(r["createdAt"].replace("Z", "+00:00"))
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=timezone.utc)
                        date_str = dt.astimezone(tz_local).strftime("%-m/%-d")
                    except Exception:
                        date_str = "?"
                    snippet = r["content"][:60] + ("…" if len(r["content"]) > 60 else "")
                    sid_str = f"#{r.get('shortId')} " if r.get("shortId") else ""
                    history_lines.append(f"  • {date_str}: {sid_str}{snippet}")
                reply += (
                    f"\n\n📋 About 「{entity_label}」 — {len(related)} related thread(s):\n"
                    + "\n".join(history_lines)
                )

        return HippoExecuteResponse(
            request_id=req.request_id, status="success",
            message=reply,
            data={
                "thread_id": thread_id,
                "short_id": next_sid,
                "category": category,
                "trigger": trigger,
                "intent_vector": intent_vector,
                "acl_tier": acl["tier"],
            },
        )

    # ── list_threads ─────────────────────────────────────────────────
    if req.intent == "list_threads":
        uid = req.user_id
        limit = min(int(req.entities.get("limit") or 10), 20)
        with engine.connect() as conn:
            rows = conn.execute(
                select(threads)
                .where(threads.c.status == "active", threads.c.triggerSource == uid)
                .order_by(threads.c.createdAt.desc())
                .limit(limit)
            ).mappings().all()
        if not rows:
            return HippoExecuteResponse(
                request_id=req.request_id, status="success",
                message="You haven't recorded any threads yet.",
            )
        tz = pytz.timezone(_DEFAULT_TZ)
        lines = []
        for r in rows:
            try:
                dt = datetime.fromisoformat(r["createdAt"].replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                date_str = dt.astimezone(tz).strftime("%-m/%-d")
            except Exception:
                date_str = ""
            sid_str = f"#{r.get('shortId')} " if r.get("shortId") else ""
            preview = r["content"][:55] + ("…" if len(r["content"]) > 55 else "")
            lines.append(f"  {sid_str}{preview} ({date_str})")
        return HippoExecuteResponse(
            request_id=req.request_id, status="success",
            message=f"Your {len(rows)} thread(s):\n" + "\n".join(lines),
        )

    # ── search_threads ───────────────────────────────────────────────
    if req.intent == "search_threads":
        query = (req.entities.get("query") or req.entities.get("content") or "").strip()
        if not query:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="INSUFFICIENT_DATA",
                message="What would you like to search for in your threads?",
            )
        uid = req.user_id
        with engine.connect() as conn:
            rows = conn.execute(
                select(threads)
                .where(threads.c.status == "active", threads.c.triggerSource == uid)
                .order_by(threads.c.createdAt.desc())
            ).mappings().all()
        if not rows:
            return HippoExecuteResponse(
                request_id=req.request_id, status="success",
                message="You have no threads to search.",
            )
        threads_text = "\n".join(f"{i}. {r['content']}" for i, r in enumerate(rows, 1))
        try:
            from services.parser import get_client
            client = get_client()
            ai_resp = await client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "You are a personal assistant helping search through the user's threads. "
                            "Find the most relevant threads and summarize what you found. "
                            "Be concise (under 200 words). If nothing is relevant, say so clearly."
                        ),
                    },
                    {"role": "user", "content": f"My threads:\n{threads_text}\n\nSearch query: {query}"},
                ],
                max_tokens=300,
                timeout=15.0,
            )
            answer = ai_resp.choices[0].message.content.strip()
        except Exception:
            matches = [r for r in rows if query.lower() in r["content"].lower()]
            if not matches:
                answer = f'No threads found matching "{query}".'
            else:
                answer = f"Found {len(matches)} matching thread(s):\n" + "\n".join(
                    f"- {r['content'][:80]}" for r in matches[:5]
                )
        return HippoExecuteResponse(request_id=req.request_id, status="success", message=answer)

    # ── thread_get ───────────────────────────────────────────────────
    if req.intent == "thread_get":
        short_id = req.entities.get("short_id")
        if short_id is None:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                message="Which thread? Usage: /thread get #<id>",
            )
        uid = req.user_id
        with engine.connect() as conn:
            row = conn.execute(
                select(threads).where(
                    threads.c.shortId == int(short_id),
                    threads.c.triggerSource == uid,
                    threads.c.status == "active",
                )
            ).mappings().first()
        if row is None:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                message=f"Thread #{short_id} not found.",
            )
        try:
            dt = datetime.fromisoformat(row["createdAt"].replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            date_str = dt.astimezone(pytz.timezone(_DEFAULT_TZ)).strftime("%-m/%-d at %-I:%M %p %Z")
        except Exception:
            date_str = row["createdAt"]
        ents = row.get("entities") or {}
        if isinstance(ents, str):
            try:
                ents = json.loads(ents)
            except Exception:
                ents = {}
        ent_parts = [", ".join(v) for v in ents.values() if v]
        msg = f"📝 Thread #{short_id} [{date_str}]\n{row['content']}"
        if ent_parts:
            msg += "\n🔑 " + " · ".join(ent_parts)
        return HippoExecuteResponse(request_id=req.request_id, status="success", message=msg)

    # ── thread_delete ────────────────────────────────────────────────
    if req.intent == "thread_delete":
        short_id = req.entities.get("short_id")
        title_query = (req.entities.get("title") or "").strip().lower()

        if short_id is None and not title_query:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                message="Which thread? Say 'delete thread #<id>' or 'delete thread <name>'.",
            )
        uid = req.user_id
        row = None
        with engine.connect() as conn:
            if short_id is not None:
                row = conn.execute(
                    select(threads).where(
                        threads.c.shortId == int(short_id),
                        threads.c.triggerSource == uid,
                    )
                ).mappings().first()
            else:
                all_rows = conn.execute(
                    select(threads).where(
                        threads.c.triggerSource == uid,
                        threads.c.status == "active",
                    )
                ).mappings().all()
                row = next((
                    r for r in all_rows
                    if title_query in (r.get("title") or "").lower()
                    or title_query in (r.get("content") or "").lower()
                ), None)
        if row is None:
            ref = f"#{short_id}" if short_id is not None else repr(title_query)
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                message=f"Thread {ref} not found.",
            )
        display_sid = row.get("shortId", short_id)
        if not req.entities.get("confirmed"):
            preview = (row["content"] or "")[:80]
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="INSUFFICIENT_DATA",
                message=f"🗑 Delete Thread #{display_sid}?\n\"{preview}\"\n\nReply yes to confirm.",
            )
        with engine.connect() as conn:
            _delete_threads(conn, [row["id"]])
            conn.commit()
        forget_threads([row["id"]], req.family_id)
        return HippoExecuteResponse(
            request_id=req.request_id, status="success",
            message=f"✅ Thread #{display_sid} deleted.",
        )

    # ── thread_link ──────────────────────────────────────────────────
    if req.intent == "thread_link":
        thread_a = req.entities.get("thread_a")
        thread_b = req.entities.get("thread_b")
        if not thread_a or not thread_b:
            return HippoExecuteResponse(request_id=req.request_id, status="error", message="Usage: /link #<id_A> #<id_B>")
        if int(thread_a) == int(thread_b):
            return HippoExecuteResponse(request_id=req.request_id, status="error", message="Cannot link a thread to itself.")
        uid = req.user_id
        with engine.connect() as conn:
            row_a = conn.execute(select(threads).where(threads.c.shortId == int(thread_a), threads.c.triggerSource == uid)).mappings().first()
            row_b = conn.execute(select(threads).where(threads.c.shortId == int(thread_b), threads.c.triggerSource == uid)).mappings().first()
        if not row_a:
            return HippoExecuteResponse(request_id=req.request_id, status="error", message=f"Thread #{thread_a} not found.")
        if not row_b:
            return HippoExecuteResponse(request_id=req.request_id, status="error", message=f"Thread #{thread_b} not found.")
        with engine.connect() as conn:
            existing = conn.execute(select(thread_links).where(
                ((thread_links.c.thread_id == row_a["id"]) & (thread_links.c.linked_thread_id == row_b["id"])) |
                ((thread_links.c.thread_id == row_b["id"]) & (thread_links.c.linked_thread_id == row_a["id"]))
            )).first()
            if not existing:
                conn.execute(insert(thread_links).values(
                    id=str(uuid.uuid4()),
                    thread_id=row_a["id"],
                    linked_thread_id=row_b["id"],
                    created_by=uid,
                    createdAt=datetime.now(timezone.utc).isoformat(),
                ))
                conn.commit()
        return HippoExecuteResponse(
            request_id=req.request_id, status="success",
            message=f"🔗 Linked #{thread_a} and #{thread_b}.",
        )

    # ── thread_unlink ────────────────────────────────────────────────
    if req.intent == "thread_unlink":
        thread_a = req.entities.get("thread_a")
        thread_b = req.entities.get("thread_b")
        if not thread_a or not thread_b:
            return HippoExecuteResponse(request_id=req.request_id, status="error", message="Usage: /unlink #<id_A> #<id_B>")
        uid = req.user_id
        with engine.connect() as conn:
            row_a = conn.execute(select(threads).where(threads.c.shortId == int(thread_a), threads.c.triggerSource == uid)).mappings().first()
            row_b = conn.execute(select(threads).where(threads.c.shortId == int(thread_b), threads.c.triggerSource == uid)).mappings().first()
        if not row_a or not row_b:
            return HippoExecuteResponse(request_id=req.request_id, status="error", message="One or both threads not found.")
        with engine.connect() as conn:
            conn.execute(delete(thread_links).where(
                ((thread_links.c.thread_id == row_a["id"]) & (thread_links.c.linked_thread_id == row_b["id"])) |
                ((thread_links.c.thread_id == row_b["id"]) & (thread_links.c.linked_thread_id == row_a["id"]))
            ))
            conn.commit()
        return HippoExecuteResponse(
            request_id=req.request_id, status="success",
            message=f"✂️ Link removed between #{thread_a} and #{thread_b}.",
        )

    # ── thread_links ─────────────────────────────────────────────────
    if req.intent == "thread_links":
        short_id = req.entities.get("short_id")
        if not short_id:
            return HippoExecuteResponse(request_id=req.request_id, status="error", message="Usage: /thread links #<id>")
        uid = req.user_id
        with engine.connect() as conn:
            target = conn.execute(select(threads).where(
                threads.c.shortId == int(short_id), threads.c.triggerSource == uid
            )).mappings().first()
        if not target:
            return HippoExecuteResponse(request_id=req.request_id, status="error", message=f"Thread #{short_id} not found.")
        with engine.connect() as conn:
            lnks = conn.execute(select(thread_links).where(
                (thread_links.c.thread_id == target["id"]) | (thread_links.c.linked_thread_id == target["id"])
            )).mappings().all()
        linked_ids = [
            lnk["linked_thread_id"] if lnk["thread_id"] == target["id"] else lnk["thread_id"]
            for lnk in lnks
        ]
        explicit_shorts: list[tuple] = []
        if linked_ids:
            with engine.connect() as conn:
                exp_rows = conn.execute(select(threads).where(threads.c.id.in_(linked_ids))).mappings().all()
            explicit_shorts = [(r.get("shortId"), r["content"][:50]) for r in exp_rows]
        tgt_ents = target.get("entities") or {}
        if isinstance(tgt_ents, str):
            try:
                tgt_ents = json.loads(tgt_ents)
            except Exception:
                tgt_ents = {}
        my_ents: set = set()
        for v in tgt_ents.values():
            my_ents.update(v)
        entity_shorts: list[tuple] = []
        if my_ents:
            with engine.connect() as conn:
                past = conn.execute(select(threads).where(
                    threads.c.triggerSource == uid,
                    threads.c.id != target["id"],
                    threads.c.status == "active",
                )).mappings().all()
            for r in past:
                r_ents = r.get("entities") or {}
                if isinstance(r_ents, str):
                    try:
                        r_ents = json.loads(r_ents)
                    except Exception:
                        r_ents = {}
                r_all: set = set()
                for v in r_ents.values():
                    r_all.update(v)
                if my_ents & r_all:
                    entity_shorts.append((r.get("shortId"), r["content"][:50]))
        lines: list[str] = []
        if explicit_shorts:
            lines.append("🔗 Explicit links:")
            for sid, snip in explicit_shorts:
                lines.append(f"  #{sid}: {snip}")
        if entity_shorts:
            lines.append("🧠 Entity-related:")
            for sid, snip in entity_shorts[:5]:
                lines.append(f"  #{sid}: {snip}")
        if not lines:
            return HippoExecuteResponse(request_id=req.request_id, status="success", message=f"Thread #{short_id} has no related threads.")
        return HippoExecuteResponse(
            request_id=req.request_id, status="success",
            message=f"Thread #{short_id} connections:\n" + "\n".join(lines),
        )

    return HippoExecuteResponse(
        request_id=req.request_id, status="error",
        error_code="NOT_FOUND", message="Unknown intent",
    )
