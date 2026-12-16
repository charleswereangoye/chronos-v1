"""Daily Briefing use case: one call for the menu, /briefing and (later) reminders."""

from __future__ import annotations

import logging

from core import runs
from core.profile import load_profile
from core.runs import Trigger

logger = logging.getLogger(__name__)


async def daily(trigger: Trigger = "telegram") -> str:
    """The briefing as a Telegram message. Never raises: a failure comes back as a message."""
    from agents.daily_updates import briefing

    async with runs.record("daily_updates", "briefing", trigger=trigger) as run:
        try:
            b = await briefing.build(owner=load_profile().owner.name.split()[0] or "the owner")
        except Exception as exc:  # the readers are a boundary: report, don't crash the bot
            logger.exception("Briefing failed")
            run.fail(str(exc))
            return f"❌ The briefing failed: {exc}"
        run.output = {
            "events": len(b.events or []),
            "emails": len(b.emails),
            "sorted_by": b.sorted_by,
            "waiting": sum(n for _, n in b.waiting),
        }
        return briefing.format_briefing(b)


# --- reminders ----------------------------------------------------------------------------

_cache = None


async def send_due_reminders(send, now=None) -> int:
    """Send each reminder that is due and wasn't sent yet. `send(text)` is awaited.

    Returns how many were sent. Does nothing when REMINDER_MINUTES isn't set.
    """
    import asyncio
    from datetime import datetime

    from agents.daily_updates import calendar_feed, reminders
    from core.db import connect, now as db_now

    global _cache
    minutes = reminders.minutes_before()
    if minutes <= 0:
        return 0
    _cache = _cache or reminders.CalendarCache()
    now = now or datetime.now(calendar_feed.timezone())
    events = await asyncio.to_thread(_cache.events, now)
    sent = 0
    for event in reminders.due(events, now, minutes):
        k = reminders.key(event)
        with connect() as conn:
            claimed = conn.execute("INSERT OR IGNORE INTO reminders_sent (key, sent_at) VALUES (?, ?)", (k, db_now())).rowcount
        if claimed:
            try:
                await send(reminders.message(event, now))
            except Exception:
                with connect() as conn:  # not delivered: let the next check try again
                    conn.execute("DELETE FROM reminders_sent WHERE key = ?", (k,))
                raise
            sent += 1
    return sent
