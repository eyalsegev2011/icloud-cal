"""Pure event logic: parsing user dates, building iCalendar text, normalising records.

Nothing in this module touches the network, so it is fully unit-tested.
"""

from __future__ import annotations

import os
import re
import uuid
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from icalendar import Calendar, Event, vRecur

from icloud_cal.client import UsageError, is_all_day


def default_tz() -> tzinfo:
    name = os.environ.get("ICLOUD_CAL_TZ")
    if name:
        try:
            return ZoneInfo(name)
        except Exception as exc:  # noqa: BLE001 - surface any bad zone name clearly
            raise UsageError(f"unknown timezone in ICLOUD_CAL_TZ: {name!r}") from exc
    local = datetime.now().astimezone().tzinfo
    assert local is not None
    return local


def resolve_tz(name: str | None) -> tzinfo:
    if not name:
        return default_tz()
    try:
        return ZoneInfo(name)
    except Exception as exc:  # noqa: BLE001
        raise UsageError(f"unknown timezone: {name!r}") from exc


_RELATIVE = re.compile(r"^\+(\d+)([dhw])$")


def parse_when(text: str, tz: tzinfo, now: datetime | None = None) -> date | datetime:
    """Parse a user date. Accepts:

    - ``now``, ``today``, ``tomorrow``
    - ``+3d``, ``+12h``, ``+2w`` (relative to now)
    - ``YYYY-MM-DD`` (a date; used for all-day events)
    - ``YYYY-MM-DDTHH:MM[:SS][+HH:MM]`` (naive values are read in ``tz``)
    """
    raw = text.strip()
    now = now or datetime.now(tz)
    lowered = raw.lower()
    if lowered == "now":
        return now.astimezone(tz)
    if lowered == "today":
        return now.astimezone(tz).date()
    if lowered == "tomorrow":
        return now.astimezone(tz).date() + timedelta(days=1)
    match = _RELATIVE.match(lowered)
    if match:
        amount, unit = int(match.group(1)), match.group(2)
        delta = {"h": timedelta(hours=amount), "d": timedelta(days=amount), "w": timedelta(weeks=amount)}[unit]
        return (now + delta).astimezone(tz)
    try:
        if len(raw) == 10:
            return date.fromisoformat(raw)
        value = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise UsageError(
            f"could not understand date {text!r}. Use YYYY-MM-DD, YYYY-MM-DDTHH:MM, now, today, tomorrow or +3d"
        ) from exc
    if value.tzinfo is None:
        value = value.replace(tzinfo=tz)
    return value


def as_datetime(value: date | datetime, tz: tzinfo) -> datetime:
    """Midnight-anchor a date; leave datetimes alone (made aware if needed)."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=tz)
    return datetime.combine(value, time(0), tzinfo=tz)


def window(start_text: str | None, end_text: str | None, days: int, tz: tzinfo, now: datetime | None = None):
    """Compute the [start, end) search window as aware datetimes."""
    now = now or datetime.now(tz)
    start_val = parse_when(start_text, tz, now) if start_text else now.astimezone(tz).date()
    start = as_datetime(start_val, tz)
    if end_text:
        end_val = parse_when(end_text, tz, now)
        # A bare date as the end means "through the end of that day".
        end = as_datetime(end_val, tz) + (timedelta(days=1) if isinstance(end_val, date) and not isinstance(end_val, datetime) else timedelta(0))
    else:
        if days < 1:
            raise UsageError("--days must be at least 1")
        end = start + timedelta(days=days)
    if end <= start:
        raise UsageError("the end of the range must be after the start")
    return start, end


def build_ics(
    *,
    title: str,
    start: date | datetime,
    end: date | datetime | None,
    location: str | None = None,
    notes: str | None = None,
    rrule: str | None = None,
    uid: str | None = None,
) -> tuple[str, str]:
    """Return (uid, ics_text) for a new VEVENT."""
    if isinstance(start, datetime) != isinstance(end, datetime) and end is not None:
        raise UsageError("start and end must both be dates or both be date-times")
    if end is None:
        end = start + timedelta(days=1) if not isinstance(start, datetime) else start + timedelta(hours=1)
    if end <= start:
        raise UsageError("the end must be after the start")

    uid = uid or f"{uuid.uuid4()}@icloud-cal"
    cal = Calendar()
    cal.add("prodid", "-//icloud-cal//EN")
    cal.add("version", "2.0")
    ev = Event()
    ev.add("uid", uid)
    ev.add("dtstamp", datetime.now(timezone.utc))
    ev.add("summary", title)
    ev.add("dtstart", _to_utc(start))
    ev.add("dtend", _to_utc(end))
    if location:
        ev.add("location", location)
    if notes:
        ev.add("description", notes)
    if rrule:
        ev.add("rrule", vRecur.from_ical(rrule))
    cal.add_component(ev)
    return uid, cal.to_ical().decode("utf-8")


def _to_utc(value: date | datetime):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    return value  # dates are written as VALUE=DATE


def _as_local(value: date | datetime, tz: tzinfo):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=tz)
        return value.astimezone(tz)
    return value


def component_to_record(ev: Any, calendar_name: str, tz: tzinfo) -> dict[str, Any]:
    """Flatten an icalendar VEVENT into a stable JSON-friendly dict."""
    start_prop = ev.get("DTSTART")
    start = start_prop.dt if start_prop is not None else None
    end_prop = ev.get("DTEND")
    duration_prop = ev.get("DURATION")
    if end_prop is not None:
        end = end_prop.dt
    elif duration_prop is not None and start is not None:
        end = start + duration_prop.dt
    else:
        end = start

    all_day = is_all_day(start)
    rrule_prop = ev.get("RRULE")
    recurrence_id = ev.get("RECURRENCE-ID")

    def iso(value):
        if value is None:
            return None
        return value.isoformat() if all_day and not isinstance(value, datetime) else _as_local(value, tz).isoformat()

    location = str(ev.get("LOCATION", "")) or None
    notes = str(ev.get("DESCRIPTION", "")) or None
    return {
        "uid": str(ev.get("UID", "")),
        "calendar": calendar_name,
        "title": str(ev.get("SUMMARY", "")),
        "start": iso(start),
        "end": iso(end),
        "all_day": all_day,
        "location": location,
        "notes": notes,
        "recurring": rrule_prop is not None or recurrence_id is not None,
        "rrule": rrule_prop.to_ical().decode("utf-8") if rrule_prop is not None else None,
    }


def sort_key(record: dict[str, Any], tz: tzinfo) -> datetime:
    value = datetime.fromisoformat(record["start"])
    if value.tzinfo is None:
        value = value.replace(tzinfo=tz)
    return value


def matches_query(record: dict[str, Any], query: str | None) -> bool:
    if not query:
        return True
    needle = query.lower()
    return any(needle in (record.get(field) or "").lower() for field in ("title", "location", "notes"))


def apply_update(ics_text: str, uid: str, *, title=None, start=None, end=None, location=None, notes=None, rrule=None, tz: tzinfo) -> str:
    """Return new ICS text with the given fields changed on the VEVENT with `uid`."""
    cal = Calendar.from_ical(ics_text)
    target = None
    for comp in cal.walk("VEVENT"):
        if str(comp.get("UID", "")) == uid and comp.get("RECURRENCE-ID") is None:
            target = comp
            break
    if target is None:
        raise UsageError("the event has no master VEVENT to update (it may be a single override of a recurring event)")

    old_start = target.get("DTSTART")
    old_end = target.get("DTEND")
    if start is not None:
        if end is None and old_start is not None and old_end is not None:
            # Keep the original duration when only the start moves.
            duration = old_end.dt - old_start.dt
            end = start + duration
        _set(target, "DTSTART", _to_utc(start))
        if end is None:
            end = start + (timedelta(days=1) if not isinstance(start, datetime) else timedelta(hours=1))
        _set(target, "DTEND", _to_utc(end))
    elif end is not None:
        _set(target, "DTEND", _to_utc(end))
    if title is not None:
        _set(target, "SUMMARY", title)
    if location is not None:
        if location == "":
            _drop(target, "LOCATION")
        else:
            _set(target, "LOCATION", location)
    if notes is not None:
        if notes == "":
            _drop(target, "DESCRIPTION")
        else:
            _set(target, "DESCRIPTION", notes)
    if rrule is not None:
        if rrule == "":
            _drop(target, "RRULE")
        else:
            _set(target, "RRULE", vRecur.from_ical(rrule))
    _set(target, "DTSTAMP", datetime.now(timezone.utc))
    return cal.to_ical().decode("utf-8")


def _set(comp, name, value):
    if name in comp:
        del comp[name]
    comp.add(name.lower(), value)


def _drop(comp, name):
    if name in comp:
        del comp[name]
