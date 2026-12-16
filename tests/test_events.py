from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from icalendar import Calendar

from icloud_cal.client import UsageError
from icloud_cal.events import (
    apply_update,
    build_ics,
    component_to_record,
    matches_query,
    parse_when,
    window,
)

TZ = ZoneInfo("Asia/Jerusalem")
NOW = datetime(2026, 12, 16, 14, 50, tzinfo=TZ)


def _vevent(ics: str):
    return Calendar.from_ical(ics).walk("VEVENT")[0]


def test_parse_keywords_and_relative():
    assert parse_when("today", TZ, NOW) == NOW.date()
    assert parse_when("tomorrow", TZ, NOW) == NOW.date() + timedelta(days=1)
    assert parse_when("+3d", TZ, NOW) == (NOW + timedelta(days=3))
    assert parse_when("+2w", TZ, NOW).date() == (NOW + timedelta(weeks=2)).date()


def test_parse_date_and_naive_datetime_uses_zone():
    assert parse_when("2026-12-23", TZ, NOW).isoformat() == "2026-12-23"
    value = parse_when("2026-12-18T08:30", TZ, NOW)
    assert value.tzinfo is not None
    assert value.utcoffset() == timedelta(hours=2)


def test_parse_rejects_garbage():
    with pytest.raises(UsageError):
        parse_when("next tuesday-ish", TZ, NOW)


def test_window_default_is_days_from_start():
    start, end = window(None, None, 7, TZ, NOW)
    assert start.date() == NOW.date()
    assert end - start == timedelta(days=7)


def test_window_bare_end_date_includes_whole_day():
    start, end = window("2026-12-18", "2026-12-18", 7, TZ, NOW)
    assert end - start == timedelta(days=1)


def test_window_rejects_inverted_range():
    with pytest.raises(UsageError):
        window("2026-12-20", "2026-12-18", 7, TZ, NOW)


def test_build_timed_event_round_trip():
    start = datetime(2026, 12, 18, 8, 30, tzinfo=TZ)
    uid, ics = build_ics(title="Lesson", start=start, end=start + timedelta(hours=1), location="Room 4", notes="bring pencil")
    ev = _vevent(ics)
    assert str(ev["UID"]) == uid
    assert str(ev["SUMMARY"]) == "Lesson"
    record = component_to_record(ev, "Work", TZ)
    assert record["title"] == "Lesson"
    assert record["location"] == "Room 4"
    assert record["notes"] == "bring pencil"
    assert record["all_day"] is False
    assert record["start"].startswith("2026-12-18T08:30")


def test_build_all_day_event_defaults_to_one_day():
    uid, ics = build_ics(title="Birthday", start=parse_when("2026-12-23", TZ, NOW), end=None)
    record = component_to_record(_vevent(ics), "Work", TZ)
    assert record["all_day"] is True
    assert record["start"] == "2026-12-23"
    assert record["end"] == "2026-12-24"


def test_build_rejects_mixed_start_and_end_types():
    with pytest.raises(UsageError):
        build_ics(title="x", start=parse_when("2026-12-23", TZ, NOW), end=datetime(2026, 12, 24, 10, tzinfo=TZ))


def test_build_recurring_event_flags_repeats():
    start = datetime(2026, 12, 20, 8, 15, tzinfo=TZ)
    _, ics = build_ics(title="School", start=start, end=start + timedelta(minutes=45), rrule="FREQ=WEEKLY;COUNT=4")
    record = component_to_record(_vevent(ics), "School", TZ)
    assert record["recurring"] is True
    assert "FREQ=WEEKLY" in record["rrule"]


def test_apply_update_changes_title_and_keeps_duration_on_move():
    start = datetime(2026, 12, 18, 8, 30, tzinfo=TZ)
    uid, ics = build_ics(title="Lesson", start=start, end=start + timedelta(minutes=90))
    new_start = datetime(2026, 12, 19, 9, 0, tzinfo=TZ)
    updated = apply_update(ics, uid, title="Math lesson", start=new_start, tz=TZ)
    record = component_to_record(_vevent(updated), "Work", TZ)
    assert record["title"] == "Math lesson"
    assert record["start"].startswith("2026-12-19T09:00")
    assert record["end"].startswith("2026-12-19T10:30")


def test_apply_update_clears_location_with_empty_string():
    start = datetime(2026, 12, 18, 8, 30, tzinfo=TZ)
    uid, ics = build_ics(title="Lesson", start=start, end=None, location="Room 4")
    updated = apply_update(ics, uid, location="", tz=TZ)
    assert component_to_record(_vevent(updated), "Work", TZ)["location"] is None


def test_apply_update_unknown_uid_is_usage_error():
    _, ics = build_ics(title="Lesson", start=datetime(2026, 12, 18, 8, tzinfo=TZ), end=None)
    with pytest.raises(UsageError):
        apply_update(ics, "does-not-exist", title="x", tz=TZ)


def test_query_matches_title_location_and_notes_case_insensitively():
    record = {"title": "Math TEST", "location": "Room 4", "notes": None}
    assert matches_query(record, "math")
    assert matches_query(record, "room")
    assert not matches_query(record, "english")
    assert matches_query(record, None)
