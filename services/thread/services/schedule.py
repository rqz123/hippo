"""The schedule: a time view of the threads that have a time (there is no schedule table).

A thread's trigger says when to remind (fire_at) and, for plans, when the thing happens
(event_at). A schedule entry is at event_at when there is one, else at fire_at; repeating
triggers (cron, read in the user's timezone) are expanded into each time in the range.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytz
from croniter import croniter

ON_SCHEDULE = ("once", "recurring")
OFF_SCHEDULE_ACK = ("dismissed", "expired")
_MAX_REPEATS = 100  # per thread and range ("every minute" must not flood the list)


def _json(value, default):
    if isinstance(value, str):
        try:
            return json.loads(value) if value else default
        except ValueError:
            return default
    return value if value is not None else default


def _utc(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def day_range(tz_name: str, first: str = "today", days: int = 1, now: datetime | None = None):
    """[start, end) in UTC for whole local days: first = today | tomorrow | yesterday."""
    tz = pytz.timezone(tz_name)
    local_now = (now or datetime.now(timezone.utc)).astimezone(tz)
    offset = {"tomorrow": 1, "yesterday": -1}.get(first, 0)
    day = local_now.date() + timedelta(days=offset)
    start = tz.localize(datetime(day.year, day.month, day.day))
    end_day = day + timedelta(days=days)
    end = tz.localize(datetime(end_day.year, end_day.month, end_day.day))
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def entries(rows, start: datetime, end: datetime, tz_name: str) -> list[dict]:
    """Schedule entries of thread rows between start and end (UTC), sorted by time."""
    tz = pytz.timezone(tz_name)
    out: list[dict] = []
    for r in rows:
        if r.get("status") != "active":
            continue
        t = _json(r.get("trigger"), {})
        if t.get("type") not in ON_SCHEDULE or t.get("ack_status") in OFF_SCHEDULE_ACK:
            continue
        ents = _json(_json(r.get("entities"), {}), {}) or {}  # stored JSON-in-JSON by add_thread
        base = {
            "id": r["id"], "shortId": r.get("shortId"),
            "title": r.get("title") or (r.get("content") or "")[:60],
            "content": r.get("content") or "", "category": r.get("category"),
            "people": ents.get("people") or [] if isinstance(ents, dict) else [],
            "triggerSource": r.get("triggerSource"), "familyId": r.get("familyId"),
            "ack_status": t.get("ack_status") or "pending", "recurring": t.get("type") == "recurring",
            "all_day": bool(t.get("all_day")),
            "cron": t.get("cron"),
        }
        if t.get("type") == "once":
            at = _utc(t.get("event_at")) or _utc(t.get("fire_at"))
            if at and start <= at < end:
                remind = _utc(t.get("fire_at"))
                out.append({**base, "at": at.isoformat(), "remind_at": remind.isoformat() if remind else None})
            continue
        cron = (t.get("cron") or "").strip()
        if len(cron.split()) == 6:  # a leading seconds field
            cron = " ".join(cron.split()[1:])
        try:
            it = croniter(cron, start.astimezone(tz) - timedelta(seconds=1))
        except (ValueError, KeyError):
            continue
        for _ in range(_MAX_REPEATS):
            at = it.get_next(datetime).astimezone(timezone.utc)
            if at >= end:
                break
            out.append({**base, "at": at.isoformat(), "remind_at": at.isoformat()})
    out.sort(key=lambda e: e["at"])
    return out
