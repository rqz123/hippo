"""Reminder times computed by rules (English); the model only for what rules do not cover."""

import os
import sys
from datetime import datetime

import pytz

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))

from services.parser import parse_english, parse_vague  # noqa: E402

TZ = pytz.timezone("America/Los_Angeles")
NOW = TZ.localize(datetime(2026, 11, 30, 9, 15))  # a Monday


def _local(r):
    return datetime.fromisoformat(r["fireAt"]).astimezone(TZ).strftime("%m-%d %H:%M")


def test_tomorrow_at_time_and_title():
    r = parse_english("remind me to take medication tomorrow at 8am", NOW)
    assert r["title"] == "take medication" and _local(r) == "12-01 08:00"


def test_bare_time_noon_and_alarm():
    assert _local(parse_english("set an alarm at 7:30am", NOW)) == "12-01 07:30"
    assert _local(parse_english("meet friends tomorrow at noon", NOW)) == "12-01 12:00"


def test_every_weekday_is_cron():
    r = parse_english("every Monday at 8am team meeting", NOW)
    assert r["cronExpression"] == "0 8 * * 1" and r["title"] == "team meeting"


def test_date_across_daylight_saving():
    r = parse_english("dentist June 15th at 3pm", NOW)
    assert _local(r) == "06-15 15:00"


def test_no_time_no_rule():
    assert parse_english("I spent 3 hours at work", NOW) is None


def test_day_part_without_an_hour():
    r = parse_vague("今晚提醒我锁门", NOW)
    assert r["title"] == "锁门" and _local(r) == "11-30 20:00"
    assert _local(parse_vague("tomorrow morning call mom", NOW)) == "12-01 08:00"


def test_date_only():
    from datetime import date
    from services.parser import parse_date_only
    now = datetime(2026, 12, 1, 17, 0)  # a Tuesday
    assert parse_date_only("Anna李下周四，也就是12/10号，从北京回到美国", now) == date(2026, 12, 10)
    assert parse_date_only("下周四十二月十号从北京回家", now) == date(2026, 12, 10)
    assert parse_date_only("下周四回家", now) == date(2026, 12, 10)
    assert parse_date_only("周五开会", now) == date(2026, 12, 4)
    assert parse_date_only("Mom flies in on Friday", now) == date(2026, 12, 4)
    assert parse_date_only("dentist Jan 5", now) == date(2027, 1, 5)
    assert parse_date_only("明天去看牙医", now) == date(2026, 12, 2)
    assert parse_date_only("今天好累", now) == date(2026, 12, 1)
    assert parse_date_only("no day here", now) is None
