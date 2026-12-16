"""Forex (gold) use cases: market scan, calendar shield, setup journal.

Every client calls these instead of the agents directly, so a scan behaves the
same from a menu, a command, a refresh button or the scheduler.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field

from core import agents, drafts, runs
from core.db import connect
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
    """Store a scanned setup as a pending trade idea. Returns its ID for the card's buttons.

    A setup shown as ready also goes into the journal, so the strategy's record
    includes every idea, not only the ones the owner took.
    """
    idea_id = drafts.create("forex", "trade_idea", setup, ttl=IDEA_TTL).id
    if setup.get("trade_action") == READY_FOR_REVIEW:
        _journal_add(idea_id, setup)
    return idea_id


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
    record_approved_setup(setup, idea_id)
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


def record_approved_setup(setup: dict[str, Any], idea_id: str | None = None) -> None:
    """Mark a setup the owner approved (took) in the journal."""
    if idea_id is None:
        return
    with connect() as conn:
        exists = conn.execute("SELECT 1 FROM journal WHERE id = ?", (idea_id,)).fetchone()
    if not exists and setup.get("key_levels", {}).get("entry_1_aggressive_fvg") is not None:
        _journal_add(idea_id, setup)
    with connect() as conn:
        conn.execute("UPDATE journal SET approved = 1 WHERE id = ?", (idea_id,))


# --- the journal ---------------------------------------------------------------------------

LOSSES_PER_DAY = 2  # the author's two-loss circuit breaker


def _journal_add(idea_id: str, setup: dict[str, Any]) -> None:
    levels = setup.get("key_levels") or {}
    if levels.get("entry_1_aggressive_fvg") is None:
        return
    shown = int(datetime.now(UTC).timestamp())
    with connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO journal (id, symbol, direction, strategy, entry_1, entry_2, stop, target_1, target_2,"
            " shown_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                idea_id, setup.get("pair"), str(setup.get("market_bias", "")).lower(), setup.get("strategy"),
                levels["entry_1_aggressive_fvg"], levels.get("entry_2_extreme_ob"), levels["stop_loss"],
                levels["target_1"], levels["target_2"], shown, shown + int(IDEA_TTL.total_seconds()),
            ),
        )


def update_journal(source=None) -> int:
    """Replay the candles since each open idea was shown. Returns how many ideas closed.

    Uses the same cached 5m candles as the scans, so it adds no download of its own.
    """
    from agents.forex_agent import instruments, market_data
    from agents.forex_agent.journal import replay

    with connect() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM journal WHERE outcome = 'open'")]
    if not rows:
        return 0
    source = source or market_data.source()
    closed = 0
    candles_by_symbol: dict[str, list] = {}
    for row in rows:
        symbol = row["symbol"]
        if symbol not in candles_by_symbol:
            try:
                inst = instruments.lookup(symbol)
            except instruments.UnknownSymbol:
                candles_by_symbol[symbol] = []
            else:
                candles_by_symbol[symbol] = market_data.fetch_timeframes(source, inst, ["5m"]).get("5m", [])
        after = [c for c in candles_by_symbol[symbol] if c.timestamp > row["shown_at"]]
        if not after:
            continue
        result = replay(row["direction"], row["entry_1"], row["entry_2"], row["stop"], row["target_1"], row["target_2"], after, row["expires_at"])
        with connect() as conn:
            conn.execute(
                "UPDATE journal SET outcome = ?, r = ?, filled = ?, closed_at = ? WHERE id = ?",
                (result.outcome, result.r, json.dumps(result.filled), result.closed_at, row["id"]),
            )
        closed += result.outcome != "open"
    return closed


def losses_today(now: datetime | None = None) -> int:
    """Approved trades that hit their stop today (UTC)."""
    now = now or datetime.now(UTC)
    day_start = int(datetime(now.year, now.month, now.day, tzinfo=UTC).timestamp())
    with connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM journal WHERE approved = 1 AND outcome = 'loss' AND closed_at >= ?", (day_start,)
        ).fetchone()[0]


def circuit_breaker(now: datetime | None = None) -> str | None:
    """Why alerts are paused for the rest of the day, or None."""
    losses = losses_today(now)
    if losses >= LOSSES_PER_DAY:
        return f"{losses} approved trades hit their stop today: alerts pause until tomorrow (two-loss rule)."
    return None


class JournalSummary(BaseModel):
    ideas: int = 0
    trades: int = 0  # ideas whose entries filled and that closed
    wins: int = 0  # win or partial win
    losses: int = 0
    breakeven: int = 0
    expired_or_missed: int = 0
    open: int = 0
    total_r: float = 0.0
    approved_trades: int = 0
    approved_r: float = 0.0
    recent: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def win_rate(self) -> float | None:
        return round(100 * self.wins / self.trades, 1) if self.trades else None


def journal_summary(limit: int = 100) -> JournalSummary:
    with connect() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM journal ORDER BY shown_at DESC LIMIT ?", (limit,))]
    s = JournalSummary(ideas=len(rows), recent=rows[:5])
    for r in rows:
        o = r["outcome"]
        if o == "open":
            s.open += 1
        elif o in ("expired", "missed"):
            s.expired_or_missed += 1
        else:
            s.trades += 1
            s.total_r += r["r"]
            s.wins += o in ("win", "partial_win")
            s.losses += o == "loss"
            s.breakeven += o == "breakeven"
            if r["approved"]:
                s.approved_trades += 1
                s.approved_r += r["r"]
    s.total_r, s.approved_r = round(s.total_r, 2), round(s.approved_r, 2)
    return s
