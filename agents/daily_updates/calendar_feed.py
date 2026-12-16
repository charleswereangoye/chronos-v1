"""Read a calendar from its secret iCal link, read-only by nature.

Settings (.env):
    CALENDAR_ICS_URL    Google Calendar: Settings -> your calendar -> Integrate
                        calendar -> "Secret address in iCal format". Treat it like a
                        password: anyone with it can read the calendar. Never logged.
    BRIEFING_TIMEZONE   e.g. Africa/Nairobi (default UTC): how "today" is defined and
                        how times are shown.

Repeating events are expanded with python-dateutil (RRULE, with skipped dates and
moved single instances). Cancelled events are dropped. Event titles can be written
by anyone who invites you, so they go through the prompt-injection screen.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from core.safety import screen

logger = logging.getLogger("Calendar")

MAX_BYTES = 5_000_000
TIMEOUT = httpx.Timeout(20.0, connect=10.0)


class CalendarError(Exception):
    """The calendar couldn't be read (not configured, network, not an iCal file)."""


@dataclass
class CalendarEvent:
    title: str
    start: datetime  # in the briefing time zone
    end: datetime
    all_day: bool
    location: str = ""


def timezone() -> ZoneInfo:
    name = os.getenv("BRIEFING_TIMEZONE", "UTC").strip() or "UTC"
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as e:
        raise CalendarError(f"BRIEFING_TIMEZONE {name!r} isn't a time zone name (e.g. Africa/Nairobi).") from e


def fetch_ics(url: str | None = None) -> bytes:
    url = url or os.getenv("CALENDAR_ICS_URL", "").strip()
    if not url:
        raise CalendarError("The calendar isn't set up: add CALENDAR_ICS_URL (your secret iCal address) to .env.")
    if url.startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    try:
        with httpx.stream("GET", url, timeout=TIMEOUT, follow_redirects=True) as resp:
            if resp.status_code != 200:
                raise CalendarError(f"The calendar link returned HTTP {resp.status_code}. Check CALENDAR_ICS_URL.")
            data = bytearray()
            for chunk in resp.iter_bytes():
                data += chunk
                if len(data) > MAX_BYTES:
                    raise CalendarError("The calendar file is over 5 MB; Chronos stopped downloading it.")
    except httpx.HTTPError as e:
        raise CalendarError(f"Couldn't download the calendar: {type(e).__name__}") from e  # no URL in the message
    if b"BEGIN:VCALENDAR" not in data[:2000]:
        raise CalendarError("The calendar link didn't return an iCal file.")
    return bytes(data)


def _as_datetime(value, tz: ZoneInfo) -> tuple[datetime, bool]:
    """(aware datetime in tz, all_day) from an iCal date or datetime. Floating times are local."""
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=tz)
        return dt.astimezone(tz), False
    if isinstance(value, date):
        return datetime.combine(value, time.min, tzinfo=tz), True
    raise ValueError(f"not a date: {value!r}")


def _dates(prop) -> list:
    """Values of an EXDATE or RDATE property, which may repeat and hold several dates."""
    if prop is None:
        return []
    props = prop if isinstance(prop, list) else [prop]
    return [d.dt for p in props for d in p.dts]


def events_between(ics: bytes, start: datetime, end: datetime, tz: ZoneInfo | None = None) -> list[CalendarEvent]:
    """Every event (and repeat) overlapping [start, end), sorted by start time."""
    import icalendar
    from dateutil.rrule import rrulestr

    tz = tz or timezone()
    try:
        cal = icalendar.Calendar.from_ical(ics)
    except ValueError as e:
        raise CalendarError(f"The calendar file couldn't be read: {e}") from e

    components = [c for c in cal.walk("VEVENT")]
    overrides: dict[tuple[str, datetime], object] = {}
    for c in components:
        if c.get("RECURRENCE-ID") is not None:
            original, _ = _as_datetime(c.decoded("RECURRENCE-ID"), tz)
            overrides[(str(c.get("UID")), original)] = c

    out: list[CalendarEvent] = []

    def add(component, begin: datetime, all_day: bool, duration: timedelta) -> None:
        if str(component.get("STATUS", "")).upper() == "CANCELLED":
            return
        finish = begin + duration
        if begin < end and finish > start:
            title = screen(str(component.get("SUMMARY", "(no title)")), source="calendar event").text or "(no title)"
            out.append(CalendarEvent(title[:200], begin, finish, all_day, str(component.get("LOCATION", ""))[:200]))

    for c in components:
        if c.get("RECURRENCE-ID") is not None or c.get("DTSTART") is None:
            continue  # moved instances are added where their series lands on them
        try:
            _expand(c, add, overrides, start, end, tz, rrulestr)
        except Exception as e:  # one odd event mustn't hide the rest of the day
            logger.warning("Skipped a calendar event that couldn't be read: %s", type(e).__name__)

    return sorted(out, key=lambda e: (e.start, e.title))


def _expand(c, add, overrides, start: datetime, end: datetime, tz: ZoneInfo, rrulestr) -> None:
    """Add one event, or each of its repeats inside the window."""
    first, all_day = _as_datetime(c.decoded("DTSTART"), tz)
    if c.get("DTEND") is not None:
        last, _ = _as_datetime(c.decoded("DTEND"), tz)
        duration = last - first
    elif c.get("DURATION") is not None:
        duration = c.decoded("DURATION")
    else:
        duration = timedelta(days=1) if all_day else timedelta(0)

    rule = c.get("RRULE")
    if rule is None:
        add(c, first, all_day, duration)
        return
    uid = str(c.get("UID"))
    skipped = {_as_datetime(d, tz)[0] for d in _dates(c.get("EXDATE"))}
    series = rrulestr(rule.to_ical().decode(), dtstart=first)
    extra = [_as_datetime(d, tz)[0] for d in _dates(c.get("RDATE"))]
    for occurrence in sorted(set(series.between(start - duration - timedelta(days=1), end, inc=True)) | set(extra)):
        occurrence = occurrence.astimezone(tz)
        if occurrence in skipped:
            continue
        moved = overrides.get((uid, occurrence))
        if moved is not None:
            m_first, m_all_day = _as_datetime(moved.decoded("DTSTART"), tz)
            m_dur = (_as_datetime(moved.decoded("DTEND"), tz)[0] - m_first) if moved.get("DTEND") is not None else duration
            add(moved, m_first, m_all_day, m_dur)
        else:
            add(c, occurrence, all_day, duration)


def today(now: datetime | None = None, ics: bytes | None = None) -> list[CalendarEvent]:
    """Today's events in the briefing time zone. Raises CalendarError."""
    tz = timezone()
    now = (now or datetime.now(tz)).astimezone(tz)
    day_start = datetime.combine(now.date(), time.min, tzinfo=tz)
    return events_between(ics if ics is not None else fetch_ics(), day_start, day_start + timedelta(days=1), tz)
