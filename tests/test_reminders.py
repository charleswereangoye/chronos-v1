"""Reminders before calendar events (step E3): off by default, sent once, light on data."""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

from agents.daily_updates import calendar_feed, reminders
from agents.daily_updates.calendar_feed import CalendarEvent
from core import briefing as briefing_core

NAIROBI = ZoneInfo("Africa/Nairobi")
NOW = datetime(2026, 12, 17, 9, 50, tzinfo=NAIROBI)


def event(title, start_min, length=15, all_day=False, location=""):
    start = NOW + timedelta(minutes=start_min)
    return CalendarEvent(title, start, start + timedelta(minutes=length), all_day, location)


def test_due_events():
    events = [event("Standup", 10), event("Lunch", 130), event("Started", -5), event("Holiday", 5, all_day=True), event("Edge", 15)]
    assert [e.title for e in reminders.due(events, NOW, 15)] == ["Standup", "Edge"]
    assert reminders.due(events, NOW, 0) == []


def test_message():
    assert reminders.message(event("Standup", 10, location="Room 2"), NOW) == "⏰ In 10 min: Standup (10:00–10:15) at Room 2"


def test_settings(monkeypatch):
    assert reminders.minutes_before() == 0  # off by default
    monkeypatch.setenv("REMINDER_MINUTES", "15")
    assert reminders.minutes_before() == 15
    monkeypatch.setenv("REMINDER_MINUTES", "soon")
    with pytest.raises(ValueError, match="whole number"):
        reminders.minutes_before()
    assert reminders.refresh_seconds() == 120 * 60


ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:a
DTSTART;TZID=Africa/Nairobi:20261217T100000
DTEND;TZID=Africa/Nairobi:20261217T101500
SUMMARY:Standup
END:VEVENT
END:VCALENDAR
"""


def test_cache_downloads_only_every_refresh_interval(monkeypatch):
    monkeypatch.setenv("BRIEFING_TIMEZONE", "Africa/Nairobi")
    downloads = []
    monkeypatch.setattr(calendar_feed, "fetch_ics", lambda url=None: downloads.append(1) or ICS)
    cache = reminders.CalendarCache()
    t = [1000.0]
    clock = lambda: t[0]  # noqa: E731
    for minutes in range(0, 120, 5):  # 24 checks over two hours...
        t[0] = 1000.0 + minutes * 60
        assert [e.title for e in cache.events(NOW, clock)] == ["Standup"]
    assert len(downloads) == 1  # ...one download
    t[0] = 1000.0 + 121 * 60
    cache.events(NOW, clock)
    assert len(downloads) == 2


def test_cache_keeps_the_last_copy_when_a_refresh_fails(monkeypatch):
    monkeypatch.setenv("BRIEFING_TIMEZONE", "Africa/Nairobi")
    monkeypatch.setattr(calendar_feed, "fetch_ics", lambda url=None: ICS)
    cache = reminders.CalendarCache()
    cache.events(NOW, lambda: 0.0)

    def offline(url=None):
        raise calendar_feed.CalendarError("network down")

    monkeypatch.setattr(calendar_feed, "fetch_ics", offline)
    assert [e.title for e in cache.events(NOW, lambda: 10**6)] == ["Standup"]
    with pytest.raises(calendar_feed.CalendarError):
        reminders.CalendarCache().events(NOW, lambda: 0.0)  # nothing cached yet: the error shows


@pytest.fixture
def calendar(monkeypatch):
    monkeypatch.setenv("BRIEFING_TIMEZONE", "Africa/Nairobi")
    monkeypatch.setattr(briefing_core, "_cache", None)
    monkeypatch.setattr(calendar_feed, "fetch_ics", lambda url=None: ICS)


async def test_off_unless_set(calendar):
    send = AsyncMock()
    assert await briefing_core.send_due_reminders(send, NOW) == 0
    send.assert_not_called()


async def test_each_reminder_is_sent_once(calendar, monkeypatch):
    monkeypatch.setenv("REMINDER_MINUTES", "15")
    send = AsyncMock()
    assert await briefing_core.send_due_reminders(send, NOW) == 1
    assert await briefing_core.send_due_reminders(send, NOW + timedelta(minutes=5)) == 0  # next check
    monkeypatch.setattr(briefing_core, "_cache", None)  # like a restart
    assert await briefing_core.send_due_reminders(send, NOW + timedelta(minutes=6)) == 0
    send.assert_awaited_once_with("⏰ In 10 min: Standup (10:00–10:15)")


async def test_a_failed_send_is_tried_again(calendar, monkeypatch):
    monkeypatch.setenv("REMINDER_MINUTES", "15")
    flaky = AsyncMock(side_effect=[RuntimeError("telegram down"), None])
    with pytest.raises(RuntimeError):
        await briefing_core.send_due_reminders(flaky, NOW)
    assert await briefing_core.send_due_reminders(flaky, NOW + timedelta(minutes=1)) == 1


async def test_scheduler_sends_to_the_owner(calendar, monkeypatch, tmp_path):
    from orchestrator import scheduler as sched

    monkeypatch.setenv("REMINDER_MINUTES", "15")
    monkeypatch.setattr(sched, "STATE_FILE", str(tmp_path / "state.json"))
    app = MagicMock()
    app.bot.send_message = AsyncMock()
    s = sched.AutonomousScheduler(app)
    s.target_chat_id = 42
    await s.run_reminders(now=NOW)
    app.bot.send_message.assert_awaited_once()
    assert app.bot.send_message.call_args.kwargs["chat_id"] == 42
