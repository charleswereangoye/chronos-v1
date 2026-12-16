"""Read-only actions the chat assistant can run for you.

"How does gold look?", "is XAUUSD buy 2650 sl 2645 good?", "what's on my calendar?",
"brief me", "show my journal", "any new jobs?". Code runs the action and its own
output is the reply, so the LLM never rewrites a number. Nothing here posts, sends
or changes anything: actions with side effects stay in their menus, where they
need your approval.

Routing is two steps, to keep ordinary chat cheap:
1. `maybe_action`: a keyword check. Most messages stop here with no extra LLM call.
2. `route`: an LLM call with a fixed list of tools (the chat.route prompt), whose
   answer must match the Route schema. Anything unclear means "none": normal chat.
"""

from __future__ import annotations

import logging
import re
from typing import Literal

from pydantic import BaseModel

from core.prompts import render
from shared.llm import generate_json_with_failover

logger = logging.getLogger("ChatTools")

Tool = Literal["none", "market_scan", "entry_check", "journal", "briefing", "calendar_today", "job_matches"]

TOOLS: dict[str, str] = {
    "market_scan": "analyse a market symbol now with the trading strategy (needs: symbol)",
    "entry_check": "check a trade the user describes: symbol, buy or sell, entry, stop, optional target (needs: entry_text)",
    "journal": "show the trade journal: how past setups played out",
    "briefing": "the daily briefing: today's calendar, important email, approvals, markets",
    "calendar_today": "today's calendar events only",
    "job_matches": "search job boards for matching remote jobs (slow: about a minute)",
}

HINTS = re.compile(
    r"\b(scan|analy[sz]e|market|chart|setup|entry|buy|sell|long|short|gold|xau|silver|btc|bitcoin|eth|"
    r"[a-z]{3}(usd|jpy|gbp|eur|chf|cad|aud|nzd)|us500|us30|nas100|ger40|spx|journal|trades?|"
    r"briefing|brief me|calendar|meetings?|schedule|agenda|today|emails?|inbox|jobs?|vacanc\w*|openings?|roles?)\b",
    re.IGNORECASE,
)


class Route(BaseModel):
    tool: Tool = "none"
    symbol: str = ""
    entry_text: str = ""


def maybe_action(text: str) -> bool:
    """Could this message be asking for an action? A cheap check before any LLM call."""
    return bool(text) and len(text) <= 500 and bool(HINTS.search(text))


def route(text: str) -> Route:
    """Which tool, if any, the message asks for. Any doubt or failure means 'none'."""
    tools = "\n".join(f"- {name}: {about}" for name, about in TOOLS.items())
    prompt = render("chat.route", tools=tools, message=text)
    try:
        answer = generate_json_with_failover(prompt_text=prompt, temperature=0.0, max_attempts=1, schema=Route)
        r = Route(**answer)
    except Exception as e:  # noqa: BLE001  routing must never break chat
        logger.warning(f"Tool routing unavailable, answering as chat: {e}")
        return Route()
    if r.tool == "market_scan" and not r.symbol.strip():
        return Route()
    if r.tool == "entry_check" and not r.entry_text.strip():
        return Route(tool="entry_check", entry_text=text)
    return r


# --- running a tool ------------------------------------------------------------------------

async def run(r: Route) -> tuple[str, str]:
    """(reply, short note for chat memory). The reply is the action's own output."""
    if r.tool == "market_scan":
        from core import markets

        result = await markets.scan(r.symbol, trigger="telegram")
        if not result.ok or not result.setup:
            return f"❌ Couldn't analyse {r.symbol}: {result.error}", f"[ran a market scan of {r.symbol}: failed]"
        return markets.summary(result.setup), f"[ran a market scan of {result.pair}: {result.setup.get('trade_action')}]"

    if r.tool == "entry_check":
        from core import markets

        check = await markets.check_entry(r.entry_text)
        if not check.ok:
            return f"❌ {check.error}", "[ran an entry check: failed]"
        text = "\n".join([f"✅ *Entry check: {check.symbol}*", f"*Verdict:* {check.verdict}", "", *check.points,
                          "", "_Analysis, not advice: Chronos never places trades._"])
        return text, f"[ran an entry check on {check.symbol}: {check.verdict}]"

    if r.tool == "journal":
        from core import markets

        s = markets.journal_summary()
        if not s.ideas:
            return "📒 The journal is empty: setups shown as ready are recorded there.", "[showed the journal]"
        win = f"{s.win_rate}%" if s.win_rate is not None else "n/a"
        text = (f"📒 *Journal* (last {s.ideas} ideas): {s.trades} traded, {s.wins} won, {s.losses} lost, "
                f"{s.open} open. Win rate {win}, total {s.total_r:+.2f}R; your approved trades {s.approved_r:+.2f}R.")
        return text, "[showed the journal]"

    if r.tool == "briefing":
        from core import briefing

        return await briefing.daily(), "[showed the daily briefing]"

    if r.tool == "calendar_today":
        import asyncio

        from agents.daily_updates import calendar_feed

        try:
            events = await asyncio.to_thread(calendar_feed.today)
        except calendar_feed.CalendarError as e:
            return f"📅 {e}", "[tried to read the calendar: not set up]"
        if not events:
            return "📅 Nothing on the calendar today.", "[read today's calendar: empty]"
        lines = ["📅 *Today*"] + [
            f"• {'all day' if e.all_day else e.start.strftime('%H:%M') + '–' + e.end.strftime('%H:%M')} {e.title}"
            for e in events
        ]
        return "\n".join(lines), f"[read today's calendar: {len(events)} events]"

    if r.tool == "job_matches":
        from core import agents

        return await agents.jobs().find_matches(), "[searched job boards for matches]"

    return "", ""
