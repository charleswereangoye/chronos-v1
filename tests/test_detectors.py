"""The pattern detectors (step D3), on hand-built candles with known answers."""

import random

import pytest

from agents.markets_agent import detectors as d
from agents.markets_agent.market_data import Candle

WICK, PIVOT_WICK = 0.2, 0.5


def bar(o, h, lo, c, i=0):
    return Candle(1_700_000_000 + i * 300, o, h, lo, c)


def zigzag(*pivots, steps=3):
    """Candles moving in straight legs between pivot closes.

    The last candle of each leg is the turning point: its wick reaches further
    (PIVOT_WICK) than any other candle's (WICK), so it is a clean swing.
    Returns (candles, {pivot number: candle index}).
    """
    candles, at = [], {}
    price = pivots[0]
    for n, target in enumerate(pivots[1:], start=1):
        up = target > price
        for k in range(1, steps + 1):
            o, c = price, pivots[n - 1] + (target - pivots[n - 1]) * k / steps
            h, lo = max(o, c) + WICK, min(o, c) - WICK
            if k == steps:  # the turning point
                if up:
                    h = c + PIVOT_WICK
                else:
                    lo = c - PIVOT_WICK
            candles.append(bar(o, h, lo, c, len(candles)))
            price = c
        at[n] = len(candles) - 1
    return candles, at


# --- swings ---------------------------------------------------------------------------------

def test_swing_high_and_low():
    candles, at = zigzag(100, 110, 105, 115, steps=3)
    found = {(s.index, s.kind, s.price) for s in d.swings(candles)}
    assert (at[1], "high", 110 + PIVOT_WICK) in found
    assert (at[2], "low", 105 - PIVOT_WICK) in found
    assert all(s.confirmed_at == s.index + 2 for s in d.swings(candles))


def test_equal_highs_are_not_a_swing():
    candles = [bar(1, 2, 0.5, 1.5, 0), bar(1.5, 3, 1, 2, 1), bar(2, 3, 1.5, 2.5, 2), bar(2.5, 2.8, 2, 2.2, 3), bar(2.2, 2.4, 1.8, 2, 4)]
    assert [s for s in d.swings(candles) if s.kind == "high"] == []


def test_no_swing_without_enough_candles_after_it():
    candles, at = zigzag(100, 110, steps=3)
    assert d.swings(candles) == []  # the top is the last candle: nothing confirms it yet


# --- structure ------------------------------------------------------------------------------

def test_bos_then_choch():
    # Up to 110, pull back to 105, break above 110 (BOS), pull back to 108,
    # rally to 112, then fall through 108 (CHOCH: the trend was up)
    candles, at = zigzag(100, 110, 105, 115, 108, 112, 100)
    breaks = d.structure_breaks(candles)
    assert [(b.kind, b.direction, b.level) for b in breaks] == [
        ("BOS", "bullish", 110 + PIVOT_WICK),
        ("CHOCH", "bearish", 108 - PIVOT_WICK),
    ]
    assert at[2] < breaks[0].index <= at[3]
    assert breaks[0].swing_index == at[1] and breaks[1].swing_index == at[4]


def test_a_wick_through_a_swing_is_not_a_break():
    candles, at = zigzag(100, 110, 105, steps=3)
    level = 110 + PIVOT_WICK
    n = len(candles)
    candles += [bar(105, level + 1, 104.8, level - 0.5, n), bar(level - 0.5, level - 0.2, 104, 104.5, n + 1)]
    assert [b for b in d.structure_breaks(candles) if b.direction == "bullish"] == []


def test_a_swing_breaks_only_once():
    candles, _ = zigzag(100, 110, 105, 118, steps=3)
    assert len([b for b in d.structure_breaks(candles) if b.direction == "bullish"]) == 1


# --- fair value gaps -----------------------------------------------------------------------------

def test_bullish_fvg_and_when_it_fills():
    candles = [
        bar(9.5, 10.0, 9.0, 9.8, 0),
        bar(9.8, 14.2, 9.7, 14.0, 1),   # displacement
        bar(14.0, 14.5, 11.0, 14.3, 2),  # its low stays above candle 0's high
        bar(14.3, 14.4, 10.5, 10.8, 3),  # back into the gap, not through it
        bar(10.8, 11.0, 9.9, 10.2, 4),   # through the whole gap
    ]
    [gap] = d.fair_value_gaps(candles)
    assert (gap.index, gap.direction, gap.top, gap.bottom, gap.filled_at) == (1, "bullish", 11.0, 10.0, 4)
    assert gap.midpoint == 10.5


def test_bearish_fvg():
    candles = [bar(20, 20.5, 19.0, 19.2, 0), bar(19.2, 19.3, 15.0, 15.2, 1), bar(15.2, 17.5, 15.0, 16.0, 2)]
    [gap] = d.fair_value_gaps(candles)
    assert (gap.direction, gap.top, gap.bottom, gap.filled_at) == ("bearish", 19.0, 17.5, None)


def test_overlapping_candles_leave_no_gap_and_min_size_filters():
    overlap = [bar(1, 2, 0.5, 1.8, 0), bar(1.8, 2.6, 1.7, 2.5, 1), bar(2.5, 2.9, 1.9, 2.7, 2)]
    assert d.fair_value_gaps(overlap) == []
    tiny = [bar(1, 2.0, 0.5, 1.9, 0), bar(1.9, 3, 1.8, 2.9, 1), bar(2.9, 3.1, 2.01, 3, 2)]
    assert len(d.fair_value_gaps(tiny)) == 1 and d.fair_value_gaps(tiny, min_size=0.05) == []


# --- order blocks ----------------------------------------------------------------------------------

def test_order_block_is_the_last_down_candle_before_the_breakout():
    candles, at = zigzag(100, 110, 105, 115)
    bos = d.structure_breaks(candles)[0]
    [ob] = [o for o in d.order_blocks(candles) if o.break_index == bos.index]
    assert ob.direction == "bullish" and ob.index == at[2]  # the candle that made the 105 low
    assert (ob.top, ob.bottom) == (candles[at[2]].high, candles[at[2]].low)
    assert ob.bottom <= ob.mean_threshold <= ob.top


def test_bearish_order_block():
    candles, at = zigzag(115, 105, 110, 100)
    [b] = d.structure_breaks(candles)
    [ob] = d.order_blocks(candles, [b])
    assert ob.direction == "bearish" and ob.index == at[2]  # the up candle that made the 110 high
    assert candles[ob.index].close > candles[ob.index].open


# --- liquidity sweeps --------------------------------------------------------------------------------

def test_sweep_of_a_swing_high():
    candles, at = zigzag(100, 110, 105, steps=3)
    level = 110 + PIVOT_WICK
    n = len(candles)
    candles += [bar(105, level + 1, 104.8, 108, n), bar(108, 108.2, 103, 103.5, n + 1)]
    [sweep] = d.liquidity_sweeps(candles)
    assert (sweep.index, sweep.direction, sweep.level, sweep.swing_index) == (n, "bearish", level, at[1])


def test_sweep_of_a_swing_low():
    candles, at = zigzag(110, 100, 105, steps=3)
    level = 100 - PIVOT_WICK
    n = len(candles)
    candles += [bar(105, 105.2, level - 1, 102, n)]
    [sweep] = d.liquidity_sweeps(candles)
    assert (sweep.direction, sweep.level) == ("bullish", level)


def test_closing_beyond_a_swing_is_a_break_not_a_sweep():
    candles, _ = zigzag(100, 110, 105, 115, steps=3)
    assert [s for s in d.liquidity_sweeps(candles) if s.direction == "bearish"] == []


# --- the author's full entry pattern -----------------------------------------------------------------

def test_sweep_then_choch_with_displacement():
    """Downtrend, a sweep of the last low, then an impulsive break up that leaves a gap:
    the pattern the author's strategy waits for before placing its two limit orders."""
    candles, at = zigzag(120, 110, 114, 104, 108, steps=3)  # lower highs, lower lows
    low = 104 - PIVOT_WICK
    n = len(candles)
    candles += [
        bar(108, 108.1, low - 1.0, 106.0, n),        # sweep: wick under the low, close back above
        bar(106.0, 106.3, 105.0, 105.2, n + 1),      # last down candle
        bar(105.2, 112.0, 105.1, 111.8, n + 2),      # displacement up
        bar(111.8, 115.0, 108.5, 114.8, n + 3),      # leaves a gap above candle n+1, closes above 108.5
    ]
    sweeps = d.liquidity_sweeps(candles)
    assert any(s.direction == "bullish" and s.level == low for s in sweeps)
    choch = [b for b in d.structure_breaks(candles) if b.kind == "CHOCH" and b.direction == "bullish"]
    assert choch, "the break above the 108 lower high changes the character to bullish"
    gaps = d.gaps_in(d.fair_value_gaps(candles), at[4], choch[-1].index, "bullish")
    assert gaps and gaps[-1].bottom == 106.3
    [ob] = [o for o in d.order_blocks(candles) if o.break_index == choch[-1].index]
    assert candles[ob.index].close < candles[ob.index].open


# --- no lookahead, and invariants on random prices -----------------------------------------------------

def random_walk(n=400, seed=7):
    rng = random.Random(seed)
    price, out = 1.1000, []
    for i in range(n):
        o = price
        c = o + rng.gauss(0, 0.0008)
        h = max(o, c) + abs(rng.gauss(0, 0.0004))
        lo = min(o, c) - abs(rng.gauss(0, 0.0004))
        out.append(bar(o, h, lo, c, i))
        price = c
    return out


@pytest.mark.parametrize("seed", [1, 7, 42])
def test_more_candles_never_change_earlier_findings(seed):
    full = random_walk(seed=seed)
    all_swings, all_breaks = d.swings(full), d.structure_breaks(full)
    all_sweeps, all_obs, all_gaps = d.liquidity_sweeps(full), d.order_blocks(full), d.fair_value_gaps(full)
    for n in range(30, len(full), 37):
        part = full[:n]
        assert d.swings(part) == [s for s in all_swings if s.confirmed_at < n]
        assert d.structure_breaks(part) == [b for b in all_breaks if b.index < n]
        assert d.liquidity_sweeps(part) == [s for s in all_sweeps if s.index < n]
        assert d.order_blocks(part) == [o for o in all_obs if o.break_index < n]
        known = [(g.index, g.direction, g.top, g.bottom) for g in all_gaps if g.index + 1 < n]
        assert [(g.index, g.direction, g.top, g.bottom) for g in d.fair_value_gaps(part)] == known


@pytest.mark.parametrize("seed", [3, 11])
def test_invariants(seed):
    candles = random_walk(seed=seed)
    for s in d.swings(candles):
        neighbours = candles[s.index - 2 : s.index] + candles[s.index + 1 : s.index + 3]
        assert all((s.price > c.high) if s.kind == "high" else (s.price < c.low) for c in neighbours)
    for g in d.fair_value_gaps(candles):
        assert g.top > g.bottom and (g.filled_at is None or g.filled_at > g.index + 1)
    for b in d.structure_breaks(candles):
        assert (candles[b.index].close > b.level) if b.direction == "bullish" else (candles[b.index].close < b.level)
    for o in d.order_blocks(candles):
        assert o.index <= o.break_index and o.top >= o.bottom
    for s in d.liquidity_sweeps(candles):
        c = candles[s.index]
        assert (c.low < s.level < c.close) if s.direction == "bullish" else (c.close < s.level < c.high)


def test_order_block_skips_an_up_candle_that_made_the_low():
    """The lowest candle can close up (a hammer): the block is the last down candle before it."""
    candles, at = zigzag(100, 110, 106, steps=3)
    n = len(candles)
    candles += [
        bar(106.0, 106.1, 104.0, 104.2, n),      # down candle: the order block
        bar(104.2, 105.5, 103.0, 105.4, n + 1),  # makes the lowest low but closes up
        bar(105.4, 109.0, 105.3, 108.9, n + 2),
        bar(108.9, 112.0, 108.8, 111.8, n + 3),  # closes above the 110 swing: BOS
    ]
    [bos] = [b for b in d.structure_breaks(candles) if b.direction == "bullish"]
    [ob] = [o for o in d.order_blocks(candles) if o.break_index == bos.index]
    assert ob.index == n and (ob.top, ob.bottom) == (106.1, 104.0)
