"""The Daily Briefing: today's events, email worth your time, what's waiting, the markets.

Code assembles every part. The LLM's only job is sorting emails into reply /
important / fyi / noise (the daily_updates.triage prompt); without an LLM, simple
rules sort them instead. Each part fails on its own: a missing calendar link or a
refused login is reported in that part, and the rest of the briefing still shows.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
import asyncio
from datetime import UTC, datetime, time, timedelta

from agents.daily_updates import calendar_feed, inbox
from agents.daily_updates.calendar_feed import CalendarEvent
from agents.daily_updates.inbox import Email
from agents.daily_updates.schemas import Triage
from core.prompts import render
from shared.llm import generate_json_with_failover

logger = logging.getLogger("Briefing")

CATEGORIES = ("reply", "important", "fyi", "noise")
NOISE_SENDERS = re.compile(r"no-?reply|newsletter|notification|digest|marketing|promo|mailer", re.I)
IMPORTANT_WORDS = re.compile(r"\b(due|deadline|overdue|invoice|payment|security|alert|verify|expir|interview|offer)\w*", re.I)


@dataclass
class SortedEmail:
    email: Email
    category: str
    why: str = ""


@dataclass
class Briefing:
    day: datetime
    events: list[CalendarEvent] | None = None
    events_note: str = ""
    emails: list[SortedEmail] = field(default_factory=list)
    emails_note: str = ""
    sorted_by: str = ""  # "llm" or "code"
    waiting: list[tuple[str, int]] = field(default_factory=list)
    markets: list[str] = field(default_factory=list)
    journal: str = ""

    def by_category(self, category: str) -> list[SortedEmail]:
        return [e for e in self.emails if e.category == category]


# --- email sorting ------------------------------------------------------------------------

def sort_by_rules(email: Email) -> SortedEmail:
    """The fallback when no LLM answers: plain rules, on the sender, subject and text."""
    text = f"{email.subject} {email.snippet}"
    if NOISE_SENDERS.search(email.sender_email) or "unsubscribe" in email.snippet.lower():
        if IMPORTANT_WORDS.search(email.subject):
            return SortedEmail(email, "important", "automated, but about something that needs attention")
        return SortedEmail(email, "noise", "automated or bulk mail")
    if IMPORTANT_WORDS.search(text):
        return SortedEmail(email, "important", "mentions a deadline, payment or alert")
    if "?" in text:
        return SortedEmail(email, "reply", "a person asking a question")
    return SortedEmail(email, "fyi", "")


def sort_emails(emails: list[Email], owner: str) -> tuple[list[SortedEmail], str]:
    """(sorted emails, 'llm' or 'code'). Emails the LLM skips are sorted by the rules."""
    if not emails:
        return [], "code"
    ids = {f"m{i}": e for i, e in enumerate(emails, start=1)}
    payload = [
        {"id": i, "from": f"{e.sender} <{e.sender_email}>", "subject": e.subject, "text": e.snippet, "unread": e.unread}
        for i, e in ids.items()
    ]
    prompt = render("daily_updates.triage", owner=owner, emails=json.dumps(payload, ensure_ascii=False, indent=1))
    try:
        answer = generate_json_with_failover(prompt_text=prompt, temperature=0.0, max_attempts=2, schema=Triage)
    except Exception as e:  # noqa: BLE001  any LLM failure: the rules sort everything
        logger.warning(f"Email sorting unavailable, using the rules: {e}")
        return [sort_by_rules(e) for e in emails], "code"
    decided = {item["id"]: item for item in answer.get("emails", []) if item.get("id") in ids}
    out = []
    for i, e in ids.items():
        item = decided.get(i)
        out.append(SortedEmail(e, item["category"], item.get("why", "")) if item else sort_by_rules(e))
    return out, "llm"


# --- the parts --------------------------------------------------------------------------------

def _waiting() -> list[tuple[str, int]]:
    from core import drafts

    labels = {
        ("social", "x_reply"): "replies on X to approve",
        ("markets", "trade_idea"): "trade ideas to approve or dismiss",
    }
    counts: dict[str, int] = {}
    for d in drafts.list_open():
        label = labels.get((d.agent, d.kind)) or ("social posts to review" if d.agent == "social" else f"{d.agent} {d.kind.replace('_', ' ')}")
        counts[label] = counts.get(label, 0) + 1
    return sorted(counts.items(), key=lambda kv: -kv[1])


async def _markets(day_start: datetime, tz) -> list[str]:
    from agents.markets_agent.strategy import load_strategy
    from core import markets as markets_core

    lines = []
    schedule = load_strategy().schedule
    if day_start.strftime("%a") in schedule.days:
        windows = []
        for a, b in schedule.windows():
            utc_day = datetime.combine(day_start.date(), time.min, tzinfo=UTC)  # windows are UTC times on this date
            local_a = (utc_day + timedelta(minutes=a)).astimezone(tz).strftime("%H:%M")
            local_b = (utc_day + timedelta(minutes=b)).astimezone(tz).strftime("%H:%M")
            windows.append(f"{local_a}–{local_b}")
        lines.append(f"Scans today for {', '.join(schedule.symbols)}: {', '.join(windows)}")
    else:
        lines.append("No scheduled scans today (not a scan day).")
    symbol = schedule.symbols[0] if schedule.symbols else "XAUUSD"
    report = await markets_core.calendar_shield(symbol, max_events=10)
    if report.ok:
        day_end = day_start + timedelta(days=1)
        today = []
        for ev in report.events:
            try:
                when = datetime.fromisoformat(ev.time_utc).astimezone(tz)
            except ValueError:
                continue
            if day_start <= when < day_end:
                today.append(f"{when.strftime('%H:%M')} {ev.country} {ev.title}")
        lines.append("High-impact news today: " + ("; ".join(today) if today else "none"))
        if report.defensive_hold:
            lines.append(f"News hold now: {report.hold_reason}")
    else:
        lines.append(f"News calendar unavailable: {report.error}")
    return lines


def _journal() -> str:
    from core import markets as markets_core

    s = markets_core.journal_summary()
    if not s.ideas:
        return ""
    return f"Journal: {s.open} open, {s.trades} traded, total {s.total_r:+.2f}R over the last {s.ideas} ideas."


async def build(now: datetime | None = None, owner: str = "the owner") -> Briefing:
    tz = calendar_feed.timezone()
    now = (now or datetime.now(tz)).astimezone(tz)
    day_start = datetime.combine(now.date(), time.min, tzinfo=tz)
    b = Briefing(day=day_start)

    # The readers and the LLM block on the network: run them off the bot's event loop
    try:
        b.events = await asyncio.to_thread(calendar_feed.today, now)
    except calendar_feed.CalendarError as e:
        b.events_note = str(e)

    try:
        mails = await asyncio.to_thread(inbox.fetch_recent, 24)
        b.emails, b.sorted_by = await asyncio.to_thread(sort_emails, mails, owner)
    except inbox.InboxError as e:
        b.emails_note = str(e)

    try:
        b.waiting = _waiting()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Approval inbox unavailable: {e}")
    try:
        b.markets = await _markets(day_start, tz)
    except Exception as e:  # noqa: BLE001
        b.markets = [f"Markets unavailable: {e}"]
    try:
        b.journal = _journal()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Journal unavailable: {e}")
    return b


# --- the message ---------------------------------------------------------------------------------

def _clean(text: str) -> str:
    return str(text).replace("*", "").replace("_", " ").replace("`", "'").replace("[", "(").replace("]", ")").strip()


def format_briefing(b: Briefing, max_per_category: int = 6) -> str:
    lines = [f"☀️ *DAILY BRIEFING*: {b.day.strftime('%A %d %B')}", "━━━━━━━━━━━━━━━━━━━━━━━"]

    lines.append("📅 *Today*")
    if b.events is None:
        lines.append(f"_{_clean(b.events_note)}_")
    elif not b.events:
        lines.append("Nothing on the calendar.")
    else:
        for e in b.events:
            when = "all day" if e.all_day else f"{e.start.strftime('%H:%M')}–{e.end.strftime('%H:%M')}"
            where = f" ({_clean(e.location)})" if e.location else ""
            lines.append(f"• `{when}` {_clean(e.title)}{where}")

    lines += ["", "✉️ *Email (last 24 hours)*"]
    if b.emails_note:
        lines.append(f"_{_clean(b.emails_note)}_")
    elif not b.emails:
        lines.append("No new email.")
    else:
        titles = {"reply": "Needs a reply", "important": "Important", "fyi": "Worth knowing"}
        for cat in ("reply", "important", "fyi"):
            group = b.by_category(cat)
            if not group:
                continue
            lines.append(f"*{titles[cat]}:*")
            for s in group[:max_per_category]:
                why = f": {_clean(s.why)}" if s.why else ""
                lines.append(f"• {_clean(s.email.sender)}, _{_clean(s.email.subject)}_{why}")
            if len(group) > max_per_category:
                lines.append(f"  …and {len(group) - max_per_category} more")
        noise = len(b.by_category("noise"))
        if noise:
            lines.append(f"_{noise} newsletters, promotions or notifications left out._")
        if b.sorted_by == "code":
            lines.append("_Sorted by simple rules (no AI available)._")

    lines += ["", "📥 *Waiting for you*"]
    lines += [f"• {n} {label}" for label, n in b.waiting] or ["Nothing waiting for approval."]

    if b.markets:
        lines += ["", "📈 *Markets*", *[f"• {_clean(m)}" for m in b.markets]]
    if b.journal:
        lines.append(f"• {_clean(b.journal)}")

    lines += ["━━━━━━━━━━━━━━━━━━━━━━━", "_Read-only: Chronos never sends email or changes your calendar._"]
    return "\n".join(lines)
