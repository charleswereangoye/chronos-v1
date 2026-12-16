from datetime import datetime, timedelta, timezone

import pytest

from agents.markets_agent.calendar_monitor import CalendarMonitor, EconomicEvent
from agents.markets_agent.coordinator import MarketsCoordinator
from agents.markets_agent.regime_analyzer import Candle, RegimeAnalyzer  # noqa: F401
from agents.markets_agent.risk_guard import RiskGuard
from orchestrator.telegram_orchestrator import format_markets_card
from shared.base_agent import AgentStatus



# ==========================================================
# 1. CalendarMonitor Tests (The Macro Gatekeeper)
# ==========================================================
def test_economic_event_dataclass():
    now = datetime.now(timezone.utc)
    event = EconomicEvent(
        title="US Non-Farm Payrolls",
        country="USD",
        impact="High",
        time_utc=now,
        forecast="180K",
        previous="150K",
    )
    d = event.to_dict()
    assert d["title"] == "US Non-Farm Payrolls"
    assert d["country"] == "USD"
    assert d["impact"] == "High"
    assert d["time_utc"] == now.isoformat()


def test_calendar_monitor_is_high_impact():
    monitor = CalendarMonitor()
    now = datetime.now(timezone.utc)

    # By impact string
    e1 = EconomicEvent("Trade Balance", "USD", "High", now)
    assert monitor.is_high_impact(e1) is True

    # By keyword
    e2 = EconomicEvent("Core CPI m/m", "USD", "Medium", now)
    assert monitor.is_high_impact(e2) is True

    e3 = EconomicEvent("FOMC Statement", "USD", "Low", now)
    assert monitor.is_high_impact(e3) is True

    # Low impact without keywords
    e4 = EconomicEvent("Minor Consumer Survey", "NZD", "Low", now)
    assert monitor.is_high_impact(e4) is False


def test_calendar_monitor_defensive_hold_windows():
    monitor = CalendarMonitor()
    ref_time = datetime(2026, 9, 11, 12, 0, 0, tzinfo=timezone.utc)

    # 1. Event scheduled in 10 minutes -> DEFENSIVE_HOLD active
    event_in_10m = EconomicEvent(
        title="US CPI YoY",
        country="USD",
        impact="High",
        time_utc=ref_time + timedelta(minutes=10),
    )
    res_10m = monitor.evaluate_defensive_hold(
        events=[event_in_10m], pair="EURUSD", reference_time=ref_time
    )
    assert res_10m["defensive_hold"] is True
    assert "DEFENSIVE_HOLD" in res_10m["hold_reason"]

    # 2. Event scheduled in 29 minutes -> DEFENSIVE_HOLD active
    event_in_29m = EconomicEvent(
        title="Non-Farm Employment Change",
        country="USD",
        impact="High",
        time_utc=ref_time + timedelta(minutes=29),
    )
    res_29m = monitor.evaluate_defensive_hold(
        events=[event_in_29m], pair="EURUSD", reference_time=ref_time
    )
    assert res_29m["defensive_hold"] is True

    # 3. Event scheduled in 45 minutes -> DEFENSIVE_HOLD NOT active
    event_in_45m = EconomicEvent(
        title="US CPI YoY",
        country="USD",
        impact="High",
        time_utc=ref_time + timedelta(minutes=45),
    )
    res_45m = monitor.evaluate_defensive_hold(
        events=[event_in_45m], pair="EURUSD", reference_time=ref_time
    )
    assert res_45m["defensive_hold"] is False

    # 4. Event released 10 minutes ago -> DEFENSIVE_HOLD active (post-release volatility window)
    event_past_10m = EconomicEvent(
        title="ECB Interest Rate Decision",
        country="EUR",
        impact="High",
        time_utc=ref_time - timedelta(minutes=10),
    )
    res_past = monitor.evaluate_defensive_hold(
        events=[event_past_10m], pair="EURUSD", reference_time=ref_time
    )
    assert res_past["defensive_hold"] is True

    # 5. Irrelevant currency -> DEFENSIVE_HOLD not triggered
    event_jpy = EconomicEvent(
        title="BOJ Rate Decision",
        country="JPY",
        impact="High",
        time_utc=ref_time + timedelta(minutes=10),
    )
    res_jpy = monitor.evaluate_defensive_hold(
        events=[event_jpy],
        pair="EURUSD",
        target_currencies=["EUR"],
        reference_time=ref_time,
    )
    assert res_jpy["defensive_hold"] is False


@pytest.mark.asyncio
async def test_calendar_monitor_agent_lifecycle():
    monitor = CalendarMonitor()
    ref_time = datetime(2026, 9, 11, 12, 0, 0, tzinfo=timezone.utc)
    injected_events = [
        {
            "title": "US CPI m/m",
            "country": "USD",
            "impact": "High",
            "time_utc": (ref_time + timedelta(minutes=15)).isoformat(),
        }
    ]
    result = await monitor.run(
        {
            "pair": "EURUSD",
            "reference_time": ref_time.isoformat(),
            "events": injected_events,
        }
    )
    assert result.status == AgentStatus.SUCCESS
    assert result.data["defensive_hold"] is True
    assert result.data["trigger_event"]["title"] == "US CPI m/m"


# ==========================================================
# 2. RegimeAnalyzer Tests (Deterministic Market State)
# ==========================================================
def test_regime_analyzer_market_sessions():
    analyzer = RegimeAnalyzer()

    # London Open: 08:30 UTC
    t_london = datetime(2026, 9, 11, 8, 30, tzinfo=timezone.utc)
    s_london = analyzer.identify_market_sessions(ref_time=t_london)
    assert s_london["is_london_open"] is True
    assert "London Open" in s_london["active_sessions"]

    # London/NY Overlap: 14:00 UTC
    t_overlap = datetime(2026, 9, 11, 14, 0, tzinfo=timezone.utc)
    s_overlap = analyzer.identify_market_sessions(ref_time=t_overlap)
    assert s_overlap["is_overlap"] is True
    assert "London/NY Overlap" in s_overlap["active_sessions"]
    assert s_overlap["liquidity_rating"] == "PEAK"

    # Asian Session: 03:00 UTC
    t_asian = datetime(2026, 9, 11, 3, 0, tzinfo=timezone.utc)
    s_asian = analyzer.identify_market_sessions(ref_time=t_asian)
    assert "Asian Session" in s_asian["active_sessions"]


def _wave_candles(count=60, price=1.0850, vol=0.0015):
    """Deterministic synthetic candles (a sine wave) for indicator tests."""
    import math

    candles = []
    for i in range(count):
        close = price + math.sin(i / 5.0) * vol * 0.5 + math.cos(i / 3.0) * vol * 0.2
        candles.append(Candle(timestamp=1_789_000_000 + i * 3600, open=price, high=max(price, close) + vol * 0.4,
                              low=min(price, close) - vol * 0.4, close=close, volume=1000.0))
        price = close
    return candles


def test_regime_analyzer_deterministic_indicators():
    analyzer = RegimeAnalyzer()
    candles = _wave_candles(60)
    assert len(candles) == 60

    # ATR test
    atr = analyzer.calculate_atr(candles, 14)
    assert atr > 0.0

    # Resampling test
    candles_4h = analyzer.resample_to_4h(candles)
    assert len(candles_4h) == 15

    # Structure & Regime evaluation
    snapshot = analyzer.evaluate_timeframe(candles, "1H")
    assert snapshot.trend in ("BULLISH", "BEARISH", "RANGE")
    assert snapshot.ema_20 > 0.0
    assert 0.0 <= snapshot.rsi_14 <= 100.0


@pytest.mark.asyncio
async def test_regime_analyzer_agent_lifecycle():
    analyzer = RegimeAnalyzer()
    now_ts = int(datetime.now(timezone.utc).timestamp())
    # Deterministic rising candles
    test_candles = [
        Candle(
            timestamp=now_ts + i * 3600,
            open=1.0800 + i * 0.0010,
            high=1.0820 + i * 0.0010,
            low=1.0795 + i * 0.0010,
            close=1.0815 + i * 0.0010,
            volume=500.0,
        )
        for i in range(40)
    ]
    raw_payload = [
        {"timestamp": c.timestamp, "open": c.open, "high": c.high, "low": c.low, "close": c.close, "volume": c.volume}
        for c in test_candles
    ]

    result = await analyzer.run({"pair": "EURUSD", "candles_1h": raw_payload})
    assert result.status == AgentStatus.SUCCESS
    assert result.data["aligned_trend"] == "BULLISH"
    assert result.data["key_resistance"] > result.data["key_support"]


# ==========================================================
# 3. RiskGuard Tests (Mathematical Safety Bounds)
# ==========================================================
def test_risk_guard_mandatory_rr_rejection():
    guard = RiskGuard()

    # LONG setup with R:R = 1.0 (Entry 1.1000, SL 1.0900 -> Risk 100 pips; TP 1.1100 -> Reward 100 pips)
    res_bad_rr = guard.validate_setup(
        direction="BUY",
        entry_price=1.1000,
        stop_loss=1.0900,
        target_price=1.1100,
        account_balance=10000.0,
        pair="EURUSD",
    )
    assert res_bad_rr.is_approved is False
    assert res_bad_rr.status == "REJECTED"
    assert res_bad_rr.risk_reward_ratio == 1.0
    assert any("Risk-to-Reward ratio" in reason for reason in res_bad_rr.rejection_reasons)

    # LONG setup with valid R:R >= 2.0 (Entry 1.1000, SL 1.0950 -> Risk 50 pips; TP 1.1120 -> Reward 120 pips -> R:R 2.4)
    res_good_rr = guard.validate_setup(
        direction="BUY",
        entry_price=1.1000,
        stop_loss=1.0950,
        target_price=1.1120,
        account_balance=10000.0,
        pair="EURUSD",
    )
    assert res_good_rr.is_approved is True
    assert res_good_rr.status == "APPROVED"
    assert res_good_rr.risk_reward_ratio == 2.4


def test_risk_guard_short_setup_geometry():
    guard = RiskGuard()

    # Valid SHORT: Stop loss above entry, target below entry
    # Entry 1.1000, SL 1.1050 (Risk 50 pips), TP 1.0850 (Reward 150 pips) -> R:R 3.0
    res_short = guard.validate_setup(
        direction="SELL",
        entry_price=1.1000,
        stop_loss=1.1050,
        target_price=1.0850,
        account_balance=10000.0,
        pair="EURUSD",
    )
    assert res_short.is_approved is True
    assert res_short.risk_reward_ratio == 3.0

    # Invalid SHORT: Stop loss below entry (structural violation)
    res_invalid_short = guard.validate_setup(
        direction="SELL",
        entry_price=1.1000,
        stop_loss=1.0950,
        target_price=1.0850,
        account_balance=10000.0,
        pair="EURUSD",
    )
    assert res_invalid_short.is_approved is False
    assert any("Structural violation" in r for r in res_invalid_short.rejection_reasons)


def test_risk_guard_maximum_1_percent_account_risk():
    guard = RiskGuard()
    balance = 10000.0  # 1% = $100 max risk
    # 50 pips risk on EURUSD ($10 per pip per lot -> $500 risk per lot)
    # Expected lots = $100 / $500 = 0.20 lots
    res = guard.validate_setup(
        direction="BUY",
        entry_price=1.0850,
        stop_loss=1.0800,
        target_price=1.0970,
        account_balance=balance,
        pair="EURUSD",
    )
    assert res.is_approved is True
    assert res.recommended_lots == 0.20
    assert res.actual_risk_dollars <= 100.0
    assert res.actual_risk_pct <= 1.0


def test_risk_guard_insufficient_balance_micro_risk():
    guard = RiskGuard()
    tiny_balance = 100.0  # 1% = $1.00 max risk
    # 100 pips risk -> 0.01 lot on EURUSD risks $10.00 (which is 10% of account!)
    res = guard.validate_setup(
        direction="BUY",
        entry_price=1.1000,
        stop_loss=1.0900,
        target_price=1.1300,
        account_balance=tiny_balance,
        pair="EURUSD",
    )
    assert res.is_approved is False
    assert any("exceeding the strict 1.0% account ceiling" in r for r in res.rejection_reasons)


# ==========================================================
# 4. The full scan: calendar -> candles -> engine -> risk -> explanation
# ==========================================================
class ScenarioData:
    """A price source serving the hand-built scenario (tests/markets_scenario.py), per interval."""

    name = "scenario"

    def __init__(self, candles):
        self.by_interval = {"5m": candles["5m"], "15m": candles["15m"], "1h": candles["1h"]}
        self.asked = []

    def candles(self, inst, interval, lookback):
        self.asked.append(interval)
        return list(self.by_interval.get(interval, []))

    def last_price(self, symbol):
        return None


@pytest.fixture
def scenario_source():
    from agents.markets_agent import market_data
    from tests.markets_scenario import world

    market_data.clear_cache()
    yield ScenarioData(world())
    market_data.clear_cache()


@pytest.mark.asyncio
async def test_markets_coordinator_approved_pipeline(scenario_source):
    """Every level comes from the engine; the risk check approves; with no LLM, the code explains."""
    coordinator = MarketsCoordinator(data=scenario_source)
    result = await coordinator.run({"pair": "XAUUSD", "account_balance": 10000.0, "calendar": {"events": []}})
    setup = result.data
    assert setup["trade_action"] == "READY_FOR_HITL_REVIEW", setup["summary_status"]
    assert setup["market_bias"] == "BULLISH" and setup["setup_status"] == "waiting"
    assert setup["key_levels"] == {"entry_1_aggressive_fvg": 107.6, "entry_2_extreme_ob": 107.3, "stop_loss": 104.0, "target_1": 111.2, "target_2": 116.5}
    risk = setup["risk_evaluation"]
    # gold: $10 a pip per lot, $50 per entry: 36 pips -> 0.13 lots, 33 pips -> 0.15 lots
    assert risk["is_approved"] and risk["lots_per_entry"] == [0.13, 0.15]
    assert risk["actual_risk_pct"] <= 1.0 and risk["risk_reward_ratio"] >= 2.0
    assert setup["explained_by"] == "code" and "107.6" in setup["thesis"]
    assert sorted(set(scenario_source.asked)) == ["15m", "1h", "5m"]


@pytest.mark.asyncio
async def test_the_llm_only_explains(scenario_source, monkeypatch):
    from agents.markets_agent import advisor

    prompts = []

    def fake_llm(prompt_text, **kwargs):
        prompts.append(str(prompt_text))
        return {"thesis": "Price swept 105.5 and changed character through 110.5; entries 107.6 and 107.3, stop 104.0."}

    monkeypatch.setattr(advisor, "generate_json_with_failover", fake_llm)
    setup = (await MarketsCoordinator(data=scenario_source).run({"pair": "XAUUSD", "calendar": {"events": []}})).data
    assert setup["explained_by"] == "llm" and setup["thesis"].startswith("Price swept")
    assert setup["key_levels"]["entry_1_aggressive_fvg"] == 107.6  # the LLM's answer can't touch a level
    assert '"entry_1_gap_midpoint": 107.6' in prompts[0]


@pytest.mark.asyncio
async def test_no_llm_call_without_a_setup(monkeypatch):
    from agents.markets_agent import advisor, market_data
    from tests.markets_scenario import world

    market_data.clear_cache()
    calls = []
    monkeypatch.setattr(advisor, "generate_json_with_failover", lambda *a, **k: calls.append(1))
    flat = world(zones=[])
    flat["1h"] = flat["1h"][:5]  # no structure on 1h: no direction
    setup = (await MarketsCoordinator(data=ScenarioData(flat)).run({"pair": "XAUUSD", "calendar": {"events": []}})).data
    assert setup["trade_action"] == "NEUTRAL_STANDBY" and "no break of structure" in setup["no_setup_reason"]
    assert setup["key_levels"] == {} and calls == []
    market_data.clear_cache()


@pytest.mark.asyncio
async def test_markets_coordinator_defensive_hold_pipeline(scenario_source):
    ref_time = datetime(2026, 9, 11, 14, 0, tzinfo=timezone.utc)
    events = [{"title": "US Non-Farm Employment", "country": "USD", "impact": "High", "time_utc": (ref_time + timedelta(minutes=20)).isoformat()}]
    result = await MarketsCoordinator(data=scenario_source).run(
        {"pair": "XAUUSD", "account_balance": 10000.0, "reference_time": ref_time.isoformat(), "calendar": {"events": events}}
    )
    assert result.status == AgentStatus.SUCCESS
    setup = result.data
    assert setup["trade_action"] == "DEFENSIVE_HOLD" and setup["defensive_hold"] is True
    assert setup["key_levels"]["entry_1_aggressive_fvg"] == 107.6  # the plan is still shown
    assert setup["explained_by"] == "code" and "news hold" in setup["thesis"]


@pytest.mark.asyncio
async def test_no_candles_means_no_analysis(scenario_source):
    from agents.markets_agent import market_data

    market_data.clear_cache()
    empty = ScenarioData({"5m": [], "15m": [], "1h": []})
    setup = (await MarketsCoordinator(data=empty).run({"pair": "XAUUSD", "calendar": {"events": []}})).data
    assert setup["trade_action"] == "DATA_UNAVAILABLE" and setup["key_levels"] == {}


@pytest.mark.asyncio
async def test_unknown_symbol_is_reported():
    setup = (await MarketsCoordinator(data=ScenarioData({"5m": [], "15m": [], "1h": []})).run({"pair": "FOOBAR"})).data
    assert setup["trade_action"] == "DATA_UNAVAILABLE" and "markets.local.toml" in setup["summary_status"]


def test_engine_card_shows_plan_evidence_and_lots():
    import asyncio

    from agents.markets_agent import market_data
    from tests.markets_scenario import world

    market_data.clear_cache()
    setup = asyncio.run(MarketsCoordinator(data=ScenarioData(world())).run({"pair": "XAUUSD", "calendar": {"events": []}})).data
    card, _ = format_markets_card(setup, "id1")
    for text in ("107.60", "107.30", "104.00", "111.20", "116.50", "0.13 lots", "0.15 lots", "Sweep of `105.50`",
                 "Change of character through `110.50`", "15m fair value gap", "1:2.62", "written by code", "never places trades"):
        assert text in card, text
    market_data.clear_cache()


def test_no_setup_card_says_why():
    card, _ = format_markets_card({"pair": "EURUSD", "trade_action": "NEUTRAL_STANDBY", "no_setup_reason": "timeframes disagree",
                                 "sessions": {"active_sessions": ["Asian Session"]}}, "id2")
    assert "No setup:* timeframes disagree" in card and "Entry 1" not in card


# ==========================================================
# 6. Telegram Orchestrator Card Formatting Tests
# ==========================================================
def test_format_markets_card():
    sample_setup = {
        "pair": "EURUSD",
        "trade_action": "READY_FOR_HITL_REVIEW",
        "market_bias": "BULLISH",
        "current_price": 1.0855,
        "key_levels": {
            "entry_1_aggressive_fvg": 1.0855,
            "entry_2_extreme_ob": None,
            "stop_loss": 1.0815,
            "target_1": 1.0895,
            "target_2": 1.0955,
        },
        "risk_evaluation": {
            "is_approved": True,
            "risk_reward_ratio": 2.5,
            "actual_risk_pct": 0.95,
            "actual_risk_dollars": 95.0,
            "recommended_lots": 0.24,
            "risk_pips": 40.0,
            "reward_pips": 100.0,
        },
        "sessions": {
            "active_sessions": ["London/NY Overlap"],
            "liquidity_rating": "PEAK",
        },
        "thesis": "Bullish trend supported by institutional order flow. Looking for long entries on pullbacks.",
        "defensive_hold": False,
    }

    card_text, reply_markup = format_markets_card(sample_setup, "test1234")

    assert "CHRONOS MARKETS ALERT" in card_text
    assert "EURUSD" in card_text
    assert "1:2.50" in card_text
    assert "0.24 Lots" in card_text
    assert "London/NY Overlap" in card_text

    # Verify inline keyboard buttons
    buttons = reply_markup.inline_keyboard
    flat_buttons = [btn for row in buttons for btn in row]
    callbacks = [btn.callback_data for btn in flat_buttons]
    assert "markets_approve_test1234" in callbacks
    assert "markets_dismiss_test1234" in callbacks
    assert "markets_refresh_EURUSD" in callbacks


# ==========================================================
# 6. Orchestrator Forex Menu & State Wiring Tests
# ==========================================================
@pytest.mark.asyncio
async def test_orchestrator_main_menu_to_markets_menu():
    from unittest.mock import AsyncMock, MagicMock
    from orchestrator.telegram_orchestrator import (
        MARKETS_MENU,
        MAIN_MENU,
        markets_menu_handler,
        main_menu_agents,
        main_menu_handler,
        receive_markets_symbol,
    )
    from telegram import ReplyKeyboardMarkup

    def update_with(text):
        update = MagicMock()
        update.effective_chat = MagicMock(id=12345)
        update.message = MagicMock()
        update.message.text = text
        update.message.reply_text = AsyncMock()
        return update

    context = MagicMock()
    number = [a.name for a in main_menu_agents()].index("markets") + 1
    update = update_with(f"{number}. 📈 Markets Agent")
    assert await main_menu_handler(update, context) == MARKETS_MENU
    text, kwargs = update.message.reply_text.call_args[0][0], update.message.reply_text.call_args[1]
    assert "Markets Agent Menu" in text
    assert isinstance(kwargs["reply_markup"], ReplyKeyboardMarkup)

    assert await markets_menu_handler(update_with("0. 🔙 Back to Main Menu"), context) == MAIN_MENU
    assert await receive_markets_symbol(update_with("0. 🔙 Back to Markets Menu"), context) == MARKETS_MENU


@pytest.mark.asyncio
async def test_format_markets_card_gold_day_trading():
    from orchestrator.telegram_orchestrator import format_markets_card

    sample_gold = {
        "pair": "XAUUSD",
        "market_bias": "BULLISH",
        "trade_action": "READY_FOR_HITL_REVIEW",
        "current_price": 2650.50,
        "key_levels": {
            "htf_ob_zone": "2648.00 - 2650.00",
            "entry_1_aggressive_fvg": 2650.50,
            "entry_2_extreme_ob": 2649.00,
            "stop_loss": 2645.50,
            "target_1": 2655.50,
            "target_2": 2662.50,
        },
        "risk_evaluation": {
            "is_approved": True,
            "risk_reward_ratio": 2.4,
            "risk_pips": 50.0,
            "reward_pips": 120.0,
            "actual_risk_pct": 1.0,
            "actual_risk_dollars": 100.0,
            "recommended_lots": 0.20,
        },
        "sessions": {
            "active_sessions": ["London Open", "London Session"],
            "liquidity_rating": "PEAK",
        },
        "regime_15m": {
            "trend": "BULLISH",
            "rsi_14": 58.5,
            "atr_14": 4.5,
        },
        "thesis": "Gold intraday structure confirms 15M EMA pullback with strong institutional buying.",
        "defensive_hold": False,
    }

    card_text, markup = format_markets_card(sample_gold, "gold1234")
    assert "CHRONOS GOLD (XAUUSD) DAY TRADE & SCALP ALERT" in card_text
    assert "XAUUSD" in card_text
    assert "2649.0" in card_text and "2662.5" in card_text  # both entries and both targets are shown
    assert "2650.50" in card_text
    assert "1:2.40" in card_text


@pytest.mark.asyncio
async def test_safe_reply_entity_parse_fallback():
    from unittest.mock import AsyncMock, MagicMock
    from orchestrator.telegram_orchestrator import safe_reply
    from telegram.error import BadRequest

    msg = MagicMock()
    sent = []

    # Telegram refuses the formatted version; the fallback must be the original text, not HTML tags
    async def mock_reply_text(text, parse_mode=None, **kwargs):
        sent.append((text, parse_mode))
        if parse_mode is not None:
            raise BadRequest("Can't parse entities: can't find end of the entity")
        return "SUCCESS_PLAIN"

    msg.reply_text = AsyncMock(side_effect=mock_reply_text)
    res = await safe_reply(msg, "Broken *Markdown_ test text")
    assert res == "SUCCESS_PLAIN"
    assert msg.reply_text.call_count == 2
    assert sent[-1] == ("Broken *Markdown_ test text", None)


@pytest.mark.asyncio
async def test_safe_reply_long_text_falls_back_piece_by_piece():
    from unittest.mock import AsyncMock, MagicMock
    from orchestrator.telegram_orchestrator import safe_reply

    msg = MagicMock()
    plain = []

    async def mock_reply_text(text, parse_mode=None, **kwargs):
        if parse_mode is not None:
            raise ValueError("bad entities")
        plain.append(text)

    msg.reply_text = AsyncMock(side_effect=mock_reply_text)
    text = "*bold* " + "x" * 9000
    await safe_reply(msg, text)
    assert "".join(plain) == text  # every piece arrives once, in order
