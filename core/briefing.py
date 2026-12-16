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
