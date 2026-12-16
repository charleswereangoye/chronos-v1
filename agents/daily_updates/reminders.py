"""Reminders before calendar events. Off unless REMINDER_MINUTES is set.

Settings (.env):
    REMINDER_MINUTES          remind this many minutes before each timed event
                              (empty or 0: reminders off)
    REMINDER_REFRESH_MINUTES  how often the calendar file is downloaded again
                              (default 120). The scheduler checks every 5 minutes
                              against the copy it already has, so this setting
                              decides how much data reminders use.

All-day events get no reminder. Each reminder is sent once, even after a restart
(the reminders_sent table).
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from agents.daily_updates import calendar_feed
from agents.daily_updates.calendar_feed import CalendarEvent


def minutes_before() -> int:
    raw = os.getenv("REMINDER_MINUTES", "").strip()
    if not raw:
        return 0
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"REMINDER_MINUTES must be a whole number of minutes, got {raw!r}") from None
    return max(value, 0)


def refresh_seconds() -> int:
    return max(int(os.getenv("REMINDER_REFRESH_MINUTES", "120") or "120"), 5) * 60


def key(event: CalendarEvent) -> str:
    """One reminder per event start: a moved event gets a new reminder."""
    return f"{event.start.isoformat()}|{event.title}"


def due(events: list[CalendarEvent], now: datetime, minutes: int) -> list[CalendarEvent]:
    """Timed events starting within the next `minutes` (not ones already started)."""
    if minutes <= 0:
        return []
    horizon = now + timedelta(minutes=minutes)
    return [e for e in events if not e.all_day and now < e.start <= horizon]


def message(event: CalendarEvent, now: datetime) -> str:
    left = max(1, round((event.start - now).total_seconds() / 60))
    where = f" at {event.location}" if event.location else ""
    return f"⏰ In {left} min: {event.title} ({event.start.strftime('%H:%M')}–{event.end.strftime('%H:%M')}){where}"


@dataclass
class _Cached:
    fetched_at: float
    ics: bytes


class CalendarCache:
    """Keeps the downloaded calendar for REMINDER_REFRESH_MINUTES."""

    def __init__(self) -> None:
        self._cached: _Cached | None = None

    def events(self, now: datetime, clock=time.monotonic) -> list[CalendarEvent]:
        """Events from now until a day ahead (so reminders work across midnight)."""
        if self._cached is None or clock() - self._cached.fetched_at >= refresh_seconds():
            try:
                self._cached = _Cached(clock(), calendar_feed.fetch_ics())
            except calendar_feed.CalendarError:
                if self._cached is None:
                    raise
                # keep the last copy; the next check tries the download again
        tz = calendar_feed.timezone()
        now = now.astimezone(tz)
        return calendar_feed.events_between(self._cached.ics, now - timedelta(minutes=1), now + timedelta(days=1), tz)
