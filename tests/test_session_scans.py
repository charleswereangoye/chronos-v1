"""Scheduled scans run only inside the strategy's session windows (step D5)."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from agents.markets_agent import strategy as st
from core import markets as markets_core

UTC = timezone.utc
MONDAY = datetime(2026, 12, 14, tzinfo=UTC)  # a Monday


def at(day_offset, hh, mm):
    return MONDAY + timedelta(days=day_offset, hours=hh, minutes=mm)


@pytest.mark.parametrize("when, open_", [
    (at(0, 7, 0), True),     # London open starts
    (at(0, 6, 59), False),
    (at(0, 9, 59), True),
    (at(0, 10, 0), False),   # the end is exclusive
    (at(0, 12, 30), True),   # New York open
    (at(0, 15, 29), True),
    (at(0, 15, 30), False),
    (at(0, 11, 0), False),   # between the windows
    (at(4, 8, 0), True),     # Friday
    (at(5, 8, 0), False),    # Saturday
    (at(6, 13, 0), False),   # Sunday
])
def test_default_windows(when, open_):
    assert st.load_strategy().schedule.is_open(when) is open_


def test_windows_are_utc_whatever_the_clock():
    nairobi = timezone(timedelta(hours=3))
    assert st.load_strategy().schedule.is_open(datetime(2026, 12, 14, 10, 30, tzinfo=nairobi))  # 07:30 UTC
    assert not st.load_strategy().schedule.is_open(datetime(2026, 12, 14, 9, 30, tzinfo=nairobi))  # 06:30 UTC


def test_bad_windows_are_refused():
    with pytest.raises(ValueError):
        st.Schedule(windows_utc=["10:00-07:00"]).windows()
    with pytest.raises(ValueError):
        st.Schedule(windows_utc=["25:00-26:00"]).windows()
    with pytest.raises(ValueError):
        st.Schedule(days=["Funday"])


@pytest.fixture
def scheduler(tmp_path, monkeypatch):
    from orchestrator import scheduler as sched

    monkeypatch.setattr(sched, "STATE_FILE", str(tmp_path / "scheduler_state.json"))
    app = MagicMock()
    app.bot.send_message = AsyncMock()
    s = sched.AutonomousScheduler(app)
    s.target_chat_id = 42
    scanned = []

    async def fake_scan(symbol, trigger="telegram"):
        scanned.append((symbol, trigger))
        return markets_core.ScanResult(pair=symbol, ok=True, setup={"pair": symbol, "trade_action": "NEUTRAL_STANDBY"})

    monkeypatch.setattr(markets_core, "scan", fake_scan)
    return s, scanned


async def test_radar_scans_inside_a_window(scheduler):
    s, scanned = scheduler
    await s.run_autonomous_markets_radar(now=at(0, 8, 0))
    assert scanned == [("XAUUSD", "schedule")]
    s.app.bot.send_message.assert_not_called()  # no setup, no alert


async def test_radar_stays_quiet_outside_windows(scheduler):
    s, scanned = scheduler
    for when in (at(0, 11, 0), at(0, 22, 0), at(5, 8, 0)):
        await s.run_autonomous_markets_radar(now=when)
    assert scanned == []


async def test_radar_scans_every_scheduled_symbol(scheduler, tmp_path, monkeypatch):
    own = tmp_path / "s.toml"
    own.write_text('[schedule]\nsymbols = ["XAUUSD", "EURUSD"]\nwindows_utc = ["00:00-24:00"]\ndays = ["Sat"]\n', encoding="utf-8")
    monkeypatch.setenv("CHRONOS_STRATEGY", str(own))
    st.load_strategy.cache_clear()
    s, scanned = scheduler
    await s.run_autonomous_markets_radar(now=at(5, 3, 0))
    assert [sym for sym, _ in scanned] == ["XAUUSD", "EURUSD"]


async def test_radar_needs_a_chat(scheduler):
    s, scanned = scheduler
    s.target_chat_id = None
    await s.run_autonomous_markets_radar(now=at(0, 8, 0))
    assert scanned == []
