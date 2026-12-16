"""Tests for core.markets: the single path every client uses to scan the market."""

import subprocess
import sys

import pytest

from agents.markets_agent.calendar_monitor import EconomicEvent
from core import markets as markets_core
from shared.base_agent import AgentResult, AgentStatus


class FakeAgent:
    """Records the payload it gets and returns a canned result."""

    def __init__(self, result=None, exc=None):
        self.result = result
        self.exc = exc
        self.payloads = []

    async def run(self, payload):
        self.payloads.append(payload)
        if self.exc:
            raise self.exc
        return self.result


def ok(data):
    return AgentResult(status=AgentStatus.SUCCESS, data=data)


def failed(message):
    return AgentResult(status=AgentStatus.FAILED, error_message=message)


@pytest.fixture
def fake_markets(monkeypatch):
    def install(agent):
        monkeypatch.setattr(markets_core.agents, "markets", lambda: agent)
        return agent

    return install


@pytest.fixture
def fake_calendar(monkeypatch):
    def install(agent):
        monkeypatch.setattr(markets_core.agents, "calendar", lambda: agent)
        return agent

    return install


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("xau/usd", "XAUUSD"), (" eur usd ", "EURUSD"), ("", "XAUUSD"), (None, "XAUUSD"), ("GOLD", "XAUUSD")],
)
def test_normalize_pair(raw, expected):
    assert markets_core.normalize_pair(raw) == expected


def test_gold_is_day_trade_other_pairs_swing():
    assert markets_core.scan_mode("XAUUSD") == "day_trade"
    assert markets_core.scan_mode("GOLD") == "day_trade"
    assert markets_core.scan_mode("EURUSD") == "swing"


def test_account_balance_from_env(monkeypatch):
    monkeypatch.setenv("FOREX_ACCOUNT_BALANCE", "2500")
    assert markets_core.account_balance() == 2500.0


@pytest.mark.parametrize("bad", ["abc", "0", "-5"])
def test_account_balance_rejects_bad_values(monkeypatch, bad):
    monkeypatch.setenv("FOREX_ACCOUNT_BALANCE", bad)
    with pytest.raises(ValueError):
        markets_core.account_balance()


async def test_scan_sends_one_consistent_payload(fake_markets, monkeypatch):
    """Menu, command, refresh and scheduler used to send different payloads; now they share one."""
    monkeypatch.setenv("FOREX_ACCOUNT_BALANCE", "10000")
    agent = fake_markets(FakeAgent(ok({"trade_action": "READY_FOR_HITL_REVIEW"})))

    result = await markets_core.scan("xau/usd")

    assert agent.payloads == [{"pair": "XAUUSD", "account_balance": 10000.0, "mode": "day_trade"}]
    assert result.ok and result.ready_for_review


async def test_scan_not_ready_when_no_setup(fake_markets):
    fake_markets(FakeAgent(ok({"trade_action": "NO_TRADE"})))
    result = await markets_core.scan("XAUUSD")
    assert result.ok and not result.ready_for_review


async def test_scan_reports_agent_failure(fake_markets):
    fake_markets(FakeAgent(failed("Yahoo returned no candles")))
    result = await markets_core.scan("XAUUSD")
    assert not result.ok
    assert result.error == "Yahoo returned no candles"
    assert not result.ready_for_review


async def test_scan_never_raises(fake_markets):
    fake_markets(FakeAgent(exc=RuntimeError("network down")))
    result = await markets_core.scan("XAUUSD")
    assert not result.ok and "network down" in result.error


async def test_calendar_shield_maps_events(fake_calendar):
    events = [{"time_utc": f"2026-12-16T13:{i:02d}:00", "country": "USD", "title": f"CPI {i}"} for i in range(8)]
    for i, ev in enumerate(events):
        ev["minutes_until"] = 10 + i
    fake_calendar(FakeAgent(ok({"high_impact_events": events, "defensive_hold": True, "hold_reason": "CPI soon"})))

    report = await markets_core.calendar_shield(max_events=5)

    assert report.ok and report.defensive_hold
    assert report.hold_reason == "CPI soon"
    assert [e.title for e in report.events] == [f"CPI {i}" for i in range(5)]


async def test_calendar_shield_failure(fake_calendar):
    fake_calendar(FakeAgent(exc=RuntimeError("feed down")))
    report = await markets_core.calendar_shield()
    assert not report.ok and "feed down" in report.error


def test_bot_startup_does_not_load_heavy_agents():
    """Importing the bot must not pull in Playwright, MoviePy or twikit (Phase 2 rule)."""
    code = (
        "import sys, orchestrator.telegram_orchestrator;"
        "heavy=[m for m in ('moviepy','playwright','twikit','scipy') if m in sys.modules];"
        "print(','.join(heavy))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""


# --- step D1 fixes ------------------------------------------------------------------------

def _event(title, country, minutes):
    from datetime import UTC, datetime, timedelta

    return EconomicEvent(title=title, country=country, impact="High", time_utc=datetime.now(UTC) + timedelta(minutes=minutes))


async def test_calendar_shield_with_the_real_calendar_lists_upcoming_events(monkeypatch):
    """Regression: the shield read a key the calendar never sets, so it always listed no events."""
    from agents.markets_agent.calendar_monitor import CalendarMonitor

    events = [_event("Old CPI", "USD", -300), _event("NFP", "USD", 90), _event("FOMC", "USD", 20), _event("Fed speech", "USD", -5)]
    monkeypatch.setattr(CalendarMonitor, "fetch_economic_calendar", lambda self, custom_url=None: events)
    monkeypatch.setattr(markets_core.agents, "calendar", CalendarMonitor)

    report = await markets_core.calendar_shield("XAUUSD")

    assert report.ok and report.defensive_hold  # FOMC in 20 minutes
    assert [e.title for e in report.events] == ["Fed speech", "FOMC", "NFP"]  # soonest first, old ones dropped


def test_calendar_hold_only_for_the_symbols_currencies():
    """Regression: any symbol with USD in it was held for every country's news."""
    from agents.markets_agent.calendar_monitor import CalendarMonitor

    cal = CalendarMonitor()
    jpy = [_event("BOJ Rate Decision", "JPY", 10)]
    assert not cal.evaluate_defensive_hold(jpy, pair="EURUSD")["defensive_hold"]
    assert cal.evaluate_defensive_hold(jpy, pair="USDJPY")["defensive_hold"]
    assert cal.evaluate_defensive_hold([_event("ECB Rate Decision", "EUR", 10)], pair="EURUSD")["defensive_hold"]
    assert not cal.evaluate_defensive_hold([_event("ECB Rate Decision", "EUR", 10)], pair="XAUUSD")["defensive_hold"]
    assert cal.evaluate_defensive_hold([_event("G20 statement", "ALL", 10)], pair="EURUSD")["defensive_hold"]


def _ready(pair="XAUUSD", bias="BULLISH"):
    return {"pair": pair, "market_bias": bias, "trade_action": markets_core.READY_FOR_REVIEW}


def test_the_same_setup_is_alerted_once_per_window():
    """Regression: the scheduler sent the same setup again every 5 minutes."""
    from core import drafts
    from core.db import connect

    assert markets_core.should_alert(_ready())
    idea = markets_core.save_idea(_ready())
    assert not markets_core.should_alert(_ready())
    assert markets_core.should_alert(_ready(bias="BEARISH"))
    assert markets_core.should_alert(_ready(pair="EURUSD"))
    assert not markets_core.should_alert({**_ready(), "trade_action": "NEUTRAL_STANDBY"})

    markets_core.dismiss_idea(idea)  # dismissing doesn't make it come back straight away
    assert not markets_core.should_alert(_ready())

    with connect() as conn:  # once the window has passed, it may alert again
        conn.execute("UPDATE drafts SET created_at = '2000-01-01T00:00:00+00:00'")
    assert markets_core.should_alert(_ready())
    assert drafts.get(idea) is not None


async def test_approve_message_shows_the_real_levels(monkeypatch):
    """Regression: it read keys that don't exist, so entry and target showed as None."""
    from unittest.mock import AsyncMock, MagicMock

    from orchestrator import telegram_orchestrator as bot

    setup = {
        **_ready(),
        "key_levels": {"entry_1_aggressive_fvg": 2650.5, "entry_2_extreme_ob": 2649.0, "stop_loss": 2645.5, "target_1": 2655.5, "target_2": 2662.5},
        "risk_evaluation": {"actual_risk_pct": 0.9, "actual_risk_dollars": 90.0, "recommended_lots": 0.18, "risk_reward_ratio": 2.4},
    }
    idea = markets_core.save_idea(setup)
    update = MagicMock()
    update.callback_query.data = f"markets_approve_{idea}"
    update.callback_query.answer = AsyncMock()
    update.callback_query.edit_message_text = AsyncMock()

    await bot.handle_callback_query(update, MagicMock())

    text = update.callback_query.edit_message_text.call_args[0][0]
    assert "None" not in text
    for value in ("2650.5", "2649.0", "2645.5", "2655.5", "2662.5"):
        assert value in text
    from core.db import connect

    with connect() as conn:  # approving marks the idea as taken in the journal
        assert conn.execute("SELECT approved FROM journal WHERE id = ?", (idea,)).fetchone()[0] == 1
