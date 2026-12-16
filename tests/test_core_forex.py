"""Tests for core.forex: the single path every client uses to scan the market."""

import subprocess
import sys

import pytest

from core import forex as forex_core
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
def fake_forex(monkeypatch):
    def install(agent):
        monkeypatch.setattr(forex_core.agents, "forex", lambda: agent)
        return agent

    return install


@pytest.fixture
def fake_calendar(monkeypatch):
    def install(agent):
        monkeypatch.setattr(forex_core.agents, "calendar", lambda: agent)
        return agent

    return install


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("xau/usd", "XAUUSD"), (" eur usd ", "EURUSD"), ("", "XAUUSD"), (None, "XAUUSD"), ("GOLD", "GOLD")],
)
def test_normalize_pair(raw, expected):
    assert forex_core.normalize_pair(raw) == expected


def test_gold_is_day_trade_other_pairs_swing():
    assert forex_core.scan_mode("XAUUSD") == "day_trade"
    assert forex_core.scan_mode("GOLD") == "day_trade"
    assert forex_core.scan_mode("EURUSD") == "swing"


def test_account_balance_from_env(monkeypatch):
    monkeypatch.setenv("FOREX_ACCOUNT_BALANCE", "2500")
    assert forex_core.account_balance() == 2500.0


@pytest.mark.parametrize("bad", ["abc", "0", "-5"])
def test_account_balance_rejects_bad_values(monkeypatch, bad):
    monkeypatch.setenv("FOREX_ACCOUNT_BALANCE", bad)
    with pytest.raises(ValueError):
        forex_core.account_balance()


async def test_scan_sends_one_consistent_payload(fake_forex, monkeypatch):
    """Menu, command, refresh and scheduler used to send different payloads; now they share one."""
    monkeypatch.setenv("FOREX_ACCOUNT_BALANCE", "10000")
    agent = fake_forex(FakeAgent(ok({"trade_action": "READY_FOR_HITL_REVIEW"})))

    result = await forex_core.scan("xau/usd")

    assert agent.payloads == [{"pair": "XAUUSD", "account_balance": 10000.0, "mode": "day_trade"}]
    assert result.ok and result.ready_for_review


async def test_scan_not_ready_when_no_setup(fake_forex):
    fake_forex(FakeAgent(ok({"trade_action": "NO_TRADE"})))
    result = await forex_core.scan("XAUUSD")
    assert result.ok and not result.ready_for_review


async def test_scan_reports_agent_failure(fake_forex):
    fake_forex(FakeAgent(failed("Yahoo returned no candles")))
    result = await forex_core.scan("XAUUSD")
    assert not result.ok
    assert result.error == "Yahoo returned no candles"
    assert not result.ready_for_review


async def test_scan_never_raises(fake_forex):
    fake_forex(FakeAgent(exc=RuntimeError("network down")))
    result = await forex_core.scan("XAUUSD")
    assert not result.ok and "network down" in result.error


async def test_calendar_shield_maps_events(fake_calendar):
    events = [{"time_utc": f"2026-12-16T13:{i:02d}:00", "country": "USD", "title": f"CPI {i}"} for i in range(8)]
    fake_calendar(FakeAgent(ok({"upcoming_high_impact": events, "defensive_hold": True, "hold_reason": "CPI soon"})))

    report = await forex_core.calendar_shield(max_events=5)

    assert report.ok and report.defensive_hold
    assert report.hold_reason == "CPI soon"
    assert [e.title for e in report.events] == [f"CPI {i}" for i in range(5)]


async def test_calendar_shield_failure(fake_calendar):
    fake_calendar(FakeAgent(exc=RuntimeError("feed down")))
    report = await forex_core.calendar_shield()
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
