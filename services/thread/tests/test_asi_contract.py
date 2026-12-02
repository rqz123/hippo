"""ASI contract tests for Thread's /hippo/execute: reminders are threads with a trigger,
the schedule is the time view of those threads. Runs on a temporary SQLite database."""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
import pytz
from sqlalchemy import create_engine, insert, select

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import database  # noqa: E402
from routers import thread as T  # noqa: E402
from routers.thread import HippoExecuteRequest, hippo_execute  # noqa: E402

TZ = pytz.timezone(T._DEFAULT_TZ)


@pytest.fixture(autouse=True)
def db(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'thread.db'}", connect_args={"check_same_thread": False})
    database.metadata.create_all(eng)
    with patch.object(T, "engine", eng):
        yield eng


def _req(intent, entities=None, user="user1"):
    return HippoExecuteRequest(request_id="test-req", user_id=user, intent=intent,
                               entities=entities or {}, timestamp="2026-04-13T08:00:00Z")


def _local(days: int, hour: int, minute: int = 0) -> datetime:
    d = datetime.now(TZ).date() + timedelta(days=days)
    return TZ.localize(datetime(d.year, d.month, d.day, hour, minute)).astimezone(timezone.utc)


def _thread(eng, sid, title, trigger=None, user="user1", status="active"):
    now = datetime.now(timezone.utc).isoformat()
    with eng.connect() as conn:
        conn.execute(insert(database.threads).values(
            id=f"t{sid}", shortId=sid, title=title, content=title.lower(), category="life",
            triggerSource=user, status=status, createdAt=now, updatedAt=now, snoozeCount=0,
            trigger=json.dumps(trigger or {"type": "none"})))
        conn.commit()


def _once(at: datetime, event: datetime | None = None, ack="pending"):
    return {"type": "once", "fire_at": at.isoformat(), "event_at": event.isoformat() if event else None,
            "cron": None, "ack_status": ack}


# ── schedule ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_schedule_shows_event_time_and_reminder_time(db):
    _thread(db, 5, "Lunch with Anna", _once(_local(1, 11, 30), _local(1, 12)))
    _thread(db, 6, "Note without a time")
    resp = await hippo_execute(_req("get_schedule", {"date": "tomorrow"}))
    assert "12:00 PM  #5 Lunch with Anna (remind 11:30 AM)" in resp.message
    assert "Note without a time" not in resp.message


@pytest.mark.asyncio
async def test_empty_day_says_nothing_on_schedule(db):
    resp = await hippo_execute(_req("get_schedule", {"date": "tomorrow"}))
    assert resp.message.startswith("Nothing on your schedule for tomorrow")


@pytest.mark.asyncio
async def test_week_expands_repeats_and_skips_dismissed_and_others(db):
    _thread(db, 1, "Take vitamins", {"type": "recurring", "cron": "0 8 * * *", "fire_at": None, "ack_status": "pending"})
    _thread(db, 2, "Dentist", _once(_local(3, 9)))
    _thread(db, 3, "Cancelled", _once(_local(2, 9), ack="dismissed"))
    _thread(db, 4, "Someone else's", _once(_local(2, 9)), user="user2")
    resp = await hippo_execute(_req("get_schedule", {"date": "week"}))
    assert resp.message.count("Take vitamins") in (6, 7)  # today's 8:00 may be in the past range start
    assert "#2 Dentist" in resp.message
    assert "Cancelled" not in resp.message and "Someone else's" not in resp.message


# ── reminders are threads ────────────────────────────────────────────

@pytest.mark.asyncio
async def test_add_reminder_without_title_asks():
    resp = await hippo_execute(_req("add_reminder"))
    assert resp.status == "error" and resp.error_code == "INSUFFICIENT_DATA"


@pytest.mark.asyncio
async def test_add_reminder_is_a_thread_on_the_schedule(db):
    at = _local(1, 15)
    parsed = {"reminder": {"title": "Call John", "type": "once", "fireAt": at.isoformat(), "cronExpression": None},
              "confidence": 0.95, "rawInterpretation": "Call John"}
    with patch.object(T, "parse_reminder", new=AsyncMock(return_value=parsed)):
        resp = await hippo_execute(_req("add_reminder", {"title": "Call John tomorrow at 3pm"}))
    assert resp.status == "success" and "Call John" in resp.message
    with db.connect() as conn:
        t = json.loads(conn.execute(select(database.threads.c.trigger)).scalar())
    assert t["type"] == "once" and t["event_at"] == t["fire_at"]
    sched = await hippo_execute(_req("get_schedule", {"date": "tomorrow"}))
    assert "3:00 PM" in sched.message and "Call John" in sched.message


@pytest.mark.asyncio
async def test_add_reminder_without_a_time_asks_when(db):
    with patch.object(T, "parse_reminder", new=AsyncMock(side_effect=Exception("model unavailable"))):
        resp = await hippo_execute(_req("add_reminder", {"title": "water plants"}))
    assert resp.error_code == "INSUFFICIENT_DATA" and "When should I remind you" in resp.message


@pytest.mark.asyncio
async def test_note_with_a_time_is_on_the_schedule_with_a_reminder_30_min_before(db):
    with patch("services.parser.get_client", side_effect=RuntimeError("no model in tests")):
        resp = await hippo_execute(_req("add_thread", {"content": "Lunch with Anna at 12pm tomorrow"}))
    assert "I'll remind you" in resp.message
    with db.connect() as conn:
        t = json.loads(conn.execute(select(database.threads.c.trigger)).scalar())
    event, fire = datetime.fromisoformat(t["event_at"]), datetime.fromisoformat(t["fire_at"])
    assert event == _local(1, 12) and event - fire == timedelta(minutes=30)


@pytest.mark.asyncio
async def test_list_reminders(db):
    resp = await hippo_execute(_req("list_reminders"))
    assert resp.message == "Nothing coming up."
    _thread(db, 1, "Call doctor", _once(_local(1, 9)))
    resp = await hippo_execute(_req("list_reminders"))
    assert resp.message.startswith("Coming up:") and "Call doctor" in resp.message


# ── web: create a thread with a time, read the schedule ──────────────

def test_web_trigger_is_normalised():
    t = T._normalize_trigger({"fire_at": "2026-12-05T18:00:00", "timezone": "America/Los_Angeles"})
    assert t["type"] == "once" and t["fire_at"] == "2026-12-06T02:00:00+00:00" == t["event_at"]
    r = T._normalize_trigger({"cron": "0 8 * * 1", "timezone": "America/Los_Angeles"})
    assert r["type"] == "recurring" and r["fire_at"]
    assert T._normalize_trigger(None)["type"] == "none"
    b = T._normalize_trigger({"fire_at": "2030-12-05T18:00:00", "timezone": "America/Los_Angeles",
                              "remind_before_min": 30})
    assert b["event_at"] == "2030-12-06T02:00:00+00:00" and b["fire_at"] == "2030-12-06T01:30:00+00:00"


# ── deleting a thread: its links go, Brain is told to forget it ─────

@pytest.mark.asyncio
async def test_thread_delete_removes_links_and_tells_brain(db):
    _thread(db, 1, "Old note")
    _thread(db, 2, "Other note")
    with db.connect() as conn:
        conn.execute(insert(database.thread_links).values(id="l1", thread_id="t1", linked_thread_id="t2",
                                                          createdAt="2026-12-01"))
        conn.commit()
    with patch.object(T, "forget_threads") as told:
        resp = await hippo_execute(_req("thread_delete", {"short_id": 1, "confirmed": True}))
    assert "deleted" in resp.message
    told.assert_called_once()
    assert told.call_args.args[0] == ["t1"]
    with db.connect() as conn:
        assert conn.execute(select(database.thread_links)).first() is None
        assert [r[0] for r in conn.execute(select(database.threads.c.id))] == ["t2"]


# ── a person corrects a thread on the web ────────────────────────────

@pytest.mark.asyncio
async def test_web_edit_corrects_text_people_and_schedules_a_day(db):
    from models import ThreadEdit
    _thread(db, 6, "CES 2023")
    with patch.object(T, "remember_thread") as told:
        out = await T.edit_thread("t6", ThreadEdit(title="David Zhang at CES", content="David Zhang 明天去 CES",
                                                   people=["David Zhang"]), None)
    assert out.title == "David Zhang at CES" and out.content == "David Zhang 明天去 CES"
    assert out.entities["people"] == ["David Zhang"]
    assert out.trigger["all_day"] is True and out.trigger["type"] == "once"
    told.assert_called_once()
    sched = await hippo_execute(_req("get_schedule", {"date": "tomorrow"}))
    assert "All day  #6 David Zhang at CES" in sched.message


@pytest.mark.asyncio
async def test_note_with_only_a_day_is_all_day_and_reminded_the_evening_before(db):
    with patch("services.parser.get_client", side_effect=RuntimeError("no model in tests")):
        resp = await hippo_execute(_req("add_thread", {"content": "Anna李下周四，也就是12/10号，从北京回到美国"}))
    assert "(all day)" in resp.message
    with db.connect() as conn:
        t = json.loads(conn.execute(select(database.threads.c.trigger)).scalar())
    event = datetime.fromisoformat(t["event_at"]).astimezone(TZ)
    assert t["all_day"] and (event.month, event.day, event.hour) == (12, 10, 0) or event.year > 2026
    if t["fire_at"]:
        fire = datetime.fromisoformat(t["fire_at"]).astimezone(TZ)
        assert (fire.date(), fire.hour) == ((event - timedelta(days=1)).date(), 20)
