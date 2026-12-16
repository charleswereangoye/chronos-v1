"""The strategy engine and the split-entry risk check (step D4a).

One hand-built bullish scenario, worked out on paper:

  5m   a downtrend (lower highs and lows), then
       n    sweep: wick to 104.5 under the 105.5 swing low, close back at 107.0;
            it closes down and makes the low, so it is the order block: 104.5-110.1 (50% = 107.3)
       n+1  a small down candle, 106.0-107.2
       n+2  displacement: closes 110.7, above the 110.5 lower high -> bullish CHOCH
       n+3  low 108.0 stays above n+1's high 107.2 -> gap 107.2-108.0 (50% = 107.6)
       n+4  drifts, no retrace yet
  1h   higher highs: bullish break; an untaken swing high at 116.5
  15m  a bullish gap 104.0-105.0 formed earlier: the zone the sweep reached

  stop     104.5 - 5 pips (0.1) = 104.0
  entry 1  107.6 (gap 50%)       entry 2  107.3 (block 50%, deeper)
  target 1 107.6 + 1 x 3.6 = 111.2
  target 2 116.5 (1h liquidity); average entry 107.45 -> (116.5 - 107.45) / 3.45 = 2.62
"""

import pytest

from agents.forex_agent import strategy as st
from agents.forex_agent.instruments import Instrument
from agents.forex_agent.market_data import Candle
from agents.forex_agent.risk_guard import RiskGuard

INST = Instrument(symbol="TEST", kind="metal", data="TEST", quote="USD", pip=0.1, contract=100, decimals=2)
T5, T15, T1H = 1_800_000_000, 1_799_000_000, 1_780_000_000


def bar(o, h, lo, c, ts):
    return Candle(ts, o, h, lo, c)


def zigzag(*pivots, steps=3, start_ts=0, every=300, wick=0.2, pivot_wick=0.5):
    candles, price = [], pivots[0]
    for n, target in enumerate(pivots[1:], start=1):
        up = target > price
        for k in range(1, steps + 1):
            o, c = price, pivots[n - 1] + (target - pivots[n - 1]) * k / steps
            h, lo = max(o, c) + wick, min(o, c) - wick
            if k == steps:
                h, lo = (c + pivot_wick, lo) if up else (h, c - pivot_wick)
            candles.append(bar(o, h, lo, c, start_ts + len(candles) * every))
            price = c
    return candles


def entry_candles(sweep_low=104.5, gap_low=108.0, extra=()):
    candles = zigzag(128, 118, 124, 112, 116, 106, 110, start_ts=T5)
    n = len(candles)
    ts = lambda i: T5 + i * 300  # noqa: E731
    candles += [
        bar(110.0, 110.1, sweep_low, 107.0, ts(n)),
        bar(107.0, 107.2, 106.0, 106.2, ts(n + 1)),
        bar(106.2, 110.8, 106.1, 110.7, ts(n + 2)),
        bar(110.7, 111.0, gap_low, 110.9, ts(n + 3)),
        bar(110.9, 111.1, 110.0, 110.5, ts(n + 4)),
    ]
    for i, (o, h, lo, c) in enumerate(extra):
        candles.append(bar(o, h, lo, c, ts(n + 5 + i)))
    return candles


def bias_candles(top=116.0):
    return zigzag(96, 108, 102, top, 106, 108, start_ts=T1H, every=3600)


def zone_candles():
    return [
        bar(103.0, 104.0, 102.5, 103.8, T15),
        bar(103.8, 106.5, 103.7, 106.3, T15 + 900),
        bar(106.3, 107.0, 105.0, 106.8, T15 + 1800),
    ]


def world(**kw):
    return {
        "5m": kw.get("entry", entry_candles()),
        "1h": kw.get("bias", bias_candles()),
        "15m": kw.get("zones", zone_candles()),
        "4h": kw.get("confirm", []),
    }


def cfg(**changes):
    base = st.load_strategy().model_dump()
    for path, value in changes.items():
        section, key = path.split("__")
        base[section][key] = value
    return st.StrategyConfig(**base)


# --- the happy path ----------------------------------------------------------------------------

def test_bullish_setup_levels_come_from_the_patterns():
    setup = st.evaluate(INST, world())
    assert isinstance(setup, st.Setup), setup
    assert setup.direction == "bullish" and setup.status == "waiting"
    assert (setup.entry_1, setup.entry_2, setup.stop) == (107.6, 107.3, 104.0)
    assert (setup.target_1, setup.target_2) == (111.2, 116.5)
    assert setup.final_rr == pytest.approx(2.62, abs=0.01)
    assert setup.average_entry == pytest.approx(107.45)
    ev = setup.evidence
    assert ev["sweep"]["level"] == 105.5 and ev["choch"]["level"] == 110.5
    assert (ev["gap"]["bottom"], ev["gap"]["top"]) == (107.2, 108.0)
    assert (ev["block"]["bottom"], ev["block"]["top"]) == (104.5, 110.1)
    assert ev["zone"]["label"] == "15m fair value gap" and ev["target_2_from"] == "1h swing"


def mirror(candles, k=220.0):
    return [Candle(c.timestamp, k - c.open, k - c.low, k - c.high, k - c.close) for c in candles]


def test_bearish_is_the_mirror_image():
    mirrored = {tf: mirror(c) for tf, c in world().items()}
    setup = st.evaluate(INST, mirrored)
    assert isinstance(setup, st.Setup), setup
    assert setup.direction == "bearish"
    assert (setup.entry_1, setup.entry_2, setup.stop) == (220 - 107.6, 220 - 107.3, 220 - 104.0)
    assert (setup.target_1, setup.target_2) == (220 - 111.2, 220 - 116.5)
    assert setup.final_rr == pytest.approx(2.62, abs=0.01)


def test_gap_only_entries():
    setup = st.evaluate(INST, world(), cfg(levels__entries="gap"))
    assert setup.entry_1 == 107.6 and setup.entry_2 is None


# --- each rule can say no, with the reason ---------------------------------------------------------

def test_no_structure_on_the_bias_timeframe():
    result = st.evaluate(INST, world(bias=[]))
    assert isinstance(result, st.NoSetup) and "no break of structure on 1h" in result.reason


def test_confirm_timeframe_disagrees():
    falling = zigzag(130, 120, 125, 110, 115, start_ts=T1H - 10**6, every=14400)
    result = st.evaluate(INST, world(confirm=falling))
    assert isinstance(result, st.NoSetup) and "disagree" in result.reason


def test_no_sweep():
    result = st.evaluate(INST, world(entry=entry_candles(sweep_low=105.8)))
    assert isinstance(result, st.NoSetup) and "sweep" in result.reason
    # Without the rule it carries on: the tighter stop (105.3) puts target 1 at 109.9,
    # which later candles already reached, so it is reported as missed instead
    relaxed = st.evaluate(INST, world(entry=entry_candles(sweep_low=105.8)), cfg(trigger__require_sweep=False, trigger__require_zone=False))
    assert isinstance(relaxed, st.NoSetup) and "missed" in relaxed.reason


def test_no_displacement_gap():
    result = st.evaluate(INST, world(entry=entry_candles(gap_low=107.0)))
    assert isinstance(result, st.NoSetup) and "displacement" in result.reason


def test_sweep_not_at_a_zone():
    only_15m = cfg(timeframes__zones=["15m"])  # the 1h candles also hold a gap at the sweep price
    result = st.evaluate(INST, world(zones=[]), only_15m)
    assert isinstance(result, st.NoSetup) and "15m order block or gap" in result.reason
    relaxed = cfg(timeframes__zones=["15m"], trigger__require_zone=False)
    assert isinstance(st.evaluate(INST, world(zones=[]), relaxed), st.Setup)


def test_target_2_too_close():
    result = st.evaluate(INST, world(bias=bias_candles(top=112.5)))
    # target 2 at the 113.0 swing: (113.0 - 107.45) / 3.45 = 1.61
    assert isinstance(result, st.NoSetup) and "1:1.61" in result.reason and "needs 1:2" in result.reason


def test_invalidated_missed_and_played_out():
    stopped = st.evaluate(INST, world(entry=entry_candles(extra=[(110.5, 110.6, 103.9, 104.5)])))
    assert isinstance(stopped, st.NoSetup) and "invalidated" in stopped.reason
    missed = st.evaluate(INST, world(entry=entry_candles(extra=[(110.5, 111.3, 110.4, 111.0)])))
    assert isinstance(missed, st.NoSetup) and "missed" in missed.reason
    done = st.evaluate(INST, world(entry=entry_candles(extra=[(110.5, 110.6, 107.5, 108.0), (108.0, 116.6, 107.9, 116.4)])))
    assert isinstance(done, st.NoSetup) and "played out" in done.reason


def test_fill_status():
    one = st.evaluate(INST, world(entry=entry_candles(extra=[(110.5, 110.6, 107.5, 108.0)])))
    assert one.status == "entry_1_filled"
    both = st.evaluate(INST, world(entry=entry_candles(extra=[(110.5, 110.6, 106.5, 107.0)])))
    assert both.status == "entries_filled"


def test_old_choch_is_ignored():
    drift = [(110.5, 110.9, 110.2, 110.6)] * 40
    result = st.evaluate(INST, world(entry=entry_candles(extra=drift)))
    assert isinstance(result, st.NoSetup) and "waiting for a 5m change of character" in result.reason


def test_too_few_candles():
    result = st.evaluate(INST, world(entry=entry_candles()[:10]))
    assert isinstance(result, st.NoSetup) and "not enough" in result.reason


# --- settings ---------------------------------------------------------------------------------------

def test_example_strategy_loads():
    cfg_ = st.load_strategy()
    assert cfg_.risk.min_final_rr == 2.0 and cfg_.levels.target_1_rr == 1.0
    assert cfg_.needed_timeframes() == ["5m", "1h", "15m", "4h"]


def test_own_strategy_file(tmp_path, monkeypatch):
    own = tmp_path / "s.toml"
    own.write_text('name = "Mine"\n[timeframes]\nconfirm = ""\nzones = ["1h"]\n[risk]\nmin_final_rr = 3.0\n', encoding="utf-8")
    monkeypatch.setenv("CHRONOS_STRATEGY", str(own))
    st.load_strategy.cache_clear()
    mine = st.load_strategy()
    assert mine.name == "Mine" and mine.risk.min_final_rr == 3.0 and mine.needed_timeframes() == ["5m", "1h"]


# --- risk: split entries, 1:2 on the final target ----------------------------------------------------

def plan(**kw):
    args = dict(direction="BUY", entries=[2650.0, 2648.0], stop_loss=2645.0, target_1=2655.0, target_2=2665.0,
                account_balance=10_000, pair="XAUUSD", account_currency="USD")
    args.update(kw)
    return RiskGuard().validate_plan(**args)


def test_split_entries_share_the_risk():
    res = plan()
    # $100 budget, $50 per entry; gold pays $10 per pip per lot
    # entry 1: 50 pips -> 0.10 lots; entry 2: 30 pips -> 0.166 -> 0.16 lots
    assert res.is_approved and res.lots == [0.1, 0.16]
    assert res.risk_dollars == pytest.approx(98.0) and res.risk_pct <= 1.0
    assert res.rr_final == pytest.approx(4.0) and res.rr_target_1 == pytest.approx(1.0)


def test_target_1_may_be_1_to_1_but_target_2_must_reach_1_to_2():
    # target 1 at 1:1 is fine; target 2 at (2656 - 2649) / 4 = 1.75 from the average entry is not
    short = plan(target_2=2656.0)
    assert not short.is_approved and "1:1.75" in short.rejection_reasons[0]
    assert plan(target_2=2656.0, min_final_rr=1.7).is_approved


def test_exactly_the_minimum_passes():
    res = plan(entries=[2650.0], target_2=2660.0)  # 10 / 5 = 2.0
    assert res.is_approved and res.rr_final == pytest.approx(2.0)


def test_risk_ceiling_cannot_be_raised():
    res = plan(max_risk_pct=5.0)
    assert res.risk_dollars <= 100.0


def test_bad_geometry_is_rejected():
    assert not plan(stop_loss=2649.0).is_approved  # stop above entry 2
    assert not plan(target_1=2649.0).is_approved
    assert not plan(target_2=2652.0).is_approved   # target 2 before target 1
    sell = plan(direction="SELL", entries=[2650.0], stop_loss=2655.0, target_1=2645.0, target_2=2635.0)
    assert sell.is_approved and sell.rr_final == pytest.approx(3.0)


def test_a_zone_formed_after_the_sweep_does_not_count():
    late = [Candle(c.timestamp + 10**7, c.open, c.high, c.low, c.close) for c in zone_candles()]
    result = st.evaluate(INST, world(zones=late), cfg(timeframes__zones=["15m"]))
    assert isinstance(result, st.NoSetup) and "15m order block or gap" in result.reason


def test_liquidity_already_taken_is_not_a_target():
    # A 1h wick through the 116.5 high (closing back below, so no break): that liquidity is gone.
    # The next untaken swing is the 5m lower high at 116.5 from the earlier downtrend.
    bias = bias_candles()
    bias.append(Candle(bias[-1].timestamp + 3600, 108.0, 117.0, 107.5, 108.2))
    setup = st.evaluate(INST, world(bias=bias))
    assert isinstance(setup, st.Setup) and setup.evidence["target_2_from"] == "5m swing"
