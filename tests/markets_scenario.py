"""The hand-built bullish scenario shared by the strategy and pipeline tests.

See tests/test_strategy.py for the levels worked out on paper.
"""

from agents.markets_agent.instruments import Instrument
from agents.markets_agent.market_data import Candle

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
