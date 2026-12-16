"""Forex (gold) use cases: market scan, calendar shield, setup journal.

Every client calls these instead of the agents directly, so a scan behaves the
same from a menu, a command, a refresh button or the scheduler.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from pydantic import BaseModel, Field

from datetime import UTC, datetime, timedelta

from core import agents, drafts, runs
from core.runs import Trigger

logger = logging.getLogger(__name__)

DEFAULT_PAIR = "XAUUSD"
READY_FOR_REVIEW = "READY_FOR_HITL_REVIEW"
# Intraday ideas go stale fast; after this the Approve button says it expired
IDEA_TTL = timedelta(hours=2)
# Calendar events released this many minutes ago still show on the shield
RECENT_MINUTES = 15


def account_balance() -> float:
    """Account size used for position sizing. Set FOREX_ACCOUNT_BALANCE in .env."""
    raw = os.getenv("FOREX_ACCOUNT_BALANCE", "10000")
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"FOREX_ACCOUNT_BALANCE must be a number, got {raw!r}") from None
    if value <= 0:
        raise ValueError("FOREX_ACCOUNT_BALANCE must be positive")
    return value


def normalize_pair(raw: str | None) -> str:
    """'xau/usd ' -> 'XAUUSD'. Empty input means gold."""
    pair = (raw or "").upper().replace("/", "").replace(" ", "").strip()
    return pair or DEFAULT_PAIR


def is_gold(pair: str) -> bool:
    pair = pair.upper()
    return "XAU" in pair or "GOLD" in pair


def scan_mode(pair: str) -> str:
    """Gold is traded intraday; other pairs are swing setups."""
    return "day_trade" if is_gold(pair) else "swing"


class ScanResult(BaseModel):
    pair: str
    ok: bool
    setup: dict[str, Any] | None = None
    error: str | None = None

    @property
    def ready_for_review(self) -> bool:
        return bool(self.ok and self.setup and self.setup.get("trade_action") == READY_FOR_REVIEW)


async def scan(pair: str | None = DEFAULT_PAIR, *, trigger: Trigger = "telegram") -> ScanResult:
    """Run the full forex pipeline for one pair. Never raises; failures come back as ok=False.

    Every scan is recorded as a run.
    """
    pair = normalize_pair(pair)
    async with runs.record("forex", "scan", trigger=trigger, input={"pair": pair}) as run:
        result = await _scan(pair)
        if result.ok:
            run.output = {"trade_action": (result.setup or {}).get("trade_action")}
        else:
            run.fail(result.error or "scan failed")
    return result


async def _scan(pair: str) -> ScanResult:
    try:
        res = await agents.forex().run(
            {"pair": pair, "account_balance": account_balance(), "mode": scan_mode(pair)}
        )
    except Exception as exc:  # the agent pipeline is a boundary; report, don't crash the client
        logger.exception("Forex scan failed for %s", pair)
        return ScanResult(pair=pair, ok=False, error=str(exc))

    if res.is_success and res.data:
        return ScanResult(pair=pair, ok=True, setup=res.data)
    return ScanResult(pair=pair, ok=False, error=res.error_message or "No data returned")


def save_idea(setup: dict[str, Any]) -> str:
    """Store a scanned setup as a pending trade idea. Returns its ID for the card's buttons."""
    return drafts.create("forex", "trade_idea", setup, ttl=IDEA_TTL).id


def should_alert(setup: dict[str, Any]) -> bool:
    """False if the same pair and direction was already shown in the last IDEA_TTL.

    The scheduler scans every few minutes; without this the same setup would be
    sent again on every scan.
    """
    if setup.get("trade_action") != READY_FOR_REVIEW:
        return False
    cutoff = datetime.now(UTC) - IDEA_TTL
    for draft in drafts.list_by_kind("forex", "trade_idea", limit=50):
        if datetime.fromisoformat(draft.created_at) < cutoff:
            break  # newest first: the rest are older
        shown = draft.payload
        if (
            shown.get("trade_action") == READY_FOR_REVIEW
            and shown.get("pair") == setup.get("pair")
            and shown.get("market_bias") == setup.get("market_bias")
        ):
            return False
    return True


def open_idea(idea_id: str) -> dict[str, Any] | None:
    """The setup behind a trade idea, or None if it was decided, dismissed or has expired."""
    draft = drafts.get_open(idea_id)
    return draft.payload if draft else None


def approve_idea(idea_id: str, via: str = "telegram") -> dict[str, Any] | None:
    """Log the idea to the journal and mark it approved. None if it is no longer open."""
    setup = open_idea(idea_id)
    if setup is None:
        return None
    record_approved_setup(setup)
    drafts.set_status(idea_id, "approved", via=via)
    return setup


def dismiss_idea(idea_id: str, via: str = "telegram") -> None:
    if open_idea(idea_id) is not None:
        drafts.set_status(idea_id, "rejected", via=via)


class CalendarEvent(BaseModel):
    time_utc: str = ""
    country: str = ""
    title: str = ""


class ShieldReport(BaseModel):
    ok: bool
    defensive_hold: bool = False
    hold_reason: str = ""
    events: list[CalendarEvent] = Field(default_factory=list)
    error: str | None = None


async def calendar_shield(pair: str = DEFAULT_PAIR, max_events: int = 5) -> ShieldReport:
    """High-impact news in the next window, and whether trading should pause."""
    try:
        res = await agents.calendar().run({"pair": normalize_pair(pair)})
    except Exception as exc:
        logger.exception("Calendar check failed")
        return ShieldReport(ok=False, error=str(exc))

    if not (res.is_success and res.data):
        return ShieldReport(ok=False, error=res.error_message or "No data returned")

    data = res.data
    # Upcoming (or released in the last few minutes) high-impact events, soonest first
    upcoming = sorted(
        (ev for ev in data.get("high_impact_events", []) if float(ev.get("minutes_until", 0)) >= -RECENT_MINUTES),
        key=lambda ev: float(ev.get("minutes_until", 0)),
    )
    events = [
        CalendarEvent(
            time_utc=str(ev.get("time_utc", "")),
            country=str(ev.get("country", "")),
            title=str(ev.get("title", "")),
        )
        for ev in upcoming[:max_events]
    ]
    return ShieldReport(
        ok=True,
        defensive_hold=bool(data.get("defensive_hold", False)),
        hold_reason=str(data.get("hold_reason", "")),
        events=events,
    )


def record_approved_setup(setup: dict[str, Any]) -> None:
    """Log a setup the owner approved to the journal."""
    agents.memory().record_forex_setup(setup)
