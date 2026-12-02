"""A note with an exact future time gets a reminder 30 minutes before."""

import os
import sys
from datetime import datetime

import pytz

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))

from routers.thread import note_event_time  # noqa: E402

TZ = pytz.timezone("America/Los_Angeles")
NOW = TZ.localize(datetime(2026, 12, 1, 17, 0))


def _local(dt):
    return dt.astimezone(TZ).strftime("%m-%d %H:%M") if dt else None


def test_plans_with_a_time():
    assert _local(note_event_time("Will have lunch with Anna at 12pm tomorrow", NOW)) == "12-02 12:00"
    assert _local(note_event_time("明天中午12点和Anna吃午饭", NOW)) == "12-02 12:00"
    assert _local(note_event_time("dinner with Tom at 7pm", NOW)) == "12-01 19:00"


def test_notes_without_a_plan():
    assert note_event_time("met the architect today about the renovation", NOW) is None
    assert note_event_time("ran into John at 3pm", NOW) is None  # earlier today, not tomorrow
    assert note_event_time("call mom tomorrow morning", NOW) is None  # no exact time
    assert note_event_time("gym every Monday at 8am", NOW) is None  # repeating: a reminder, not a note
