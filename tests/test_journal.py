"""Replaying a setup's outcome from later candles (step D6)."""

from agents.markets_agent.journal import replay
from agents.markets_agent.market_data import Candle


def c(i, h, lo):
    return Candle(1000 + i * 300, (h + lo) / 2, h, lo, (h + lo) / 2)


ARGS = dict(direction="bullish", entry_1=107.6, entry_2=107.3, stop=104.0, target_1=111.2, target_2=116.5, expires_after=10**9)


def test_both_fill_then_stop_is_minus_1r():
    r = replay(candles=[c(0, 108, 107.2), c(1, 107.5, 103.9)], **ARGS)
    assert r.outcome == "loss" and r.r == -1.0 and r.filled == [1, 2]


def test_target_1_then_break_even():
    r = replay(candles=[c(0, 108, 107.5), c(1, 111.3, 108), c(2, 110, 107.0)], **ARGS)
    assert r.outcome == "partial_win" and r.r == 0.5  # entry 1: +1R x 0.5; entry 2 never filled


def test_full_run_to_target_2():
    r = replay(candles=[c(0, 108, 107.2), c(1, 111.3, 108), c(2, 116.6, 111)], **ARGS)
    # entry 1 at target 1: 0.5 x 1R; entry 2 at target 2: 0.5 x (116.5-107.3)/3.3 = 1.39
    assert r.outcome == "win" and r.r == 1.89


def test_stop_counts_first_inside_a_candle():
    r = replay(candles=[c(0, 112, 103.5)], **ARGS)
    assert r.outcome == "loss"


def test_expired_and_missed():
    assert replay(candles=[c(0, 109, 108)], **{**ARGS, "expires_after": 1200}).outcome == "open"
    assert replay(candles=[c(5, 109, 108)], **{**ARGS, "expires_after": 900}).outcome == "expired"
    assert replay(candles=[c(0, 111.5, 108)], **ARGS).outcome == "missed"
