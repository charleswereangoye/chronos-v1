"""Price-action patterns found by code, not by the LLM (Smart Money Concepts).

Every detector is a pure function of a list of candles, oldest first:

- swings              swing highs and lows (fractal pivots)
- structure_breaks    break of structure (BOS) and change of character (CHoCH)
- fair_value_gaps     three-candle imbalances (FVG), with when each was filled
- order_blocks        the last opposite candle before the move that broke structure
- liquidity_sweeps    a wick through a swing that closes back inside

No lookahead: whatever a detector reports for a candle depends only on candles up
to the moment it became known (a swing is known once `right` more candles have
closed). Feeding more candles never changes or removes earlier findings, only adds
to them, so the same code can be checked bar by bar on history. The one field that
looks forward is FVG.filled_at, which records what happened later by design.

Indices refer to positions in the candle list.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from agents.markets_agent.market_data import Candle

Direction = Literal["bullish", "bearish"]


@dataclass(frozen=True)
class Swing:
    index: int
    kind: Literal["high", "low"]
    price: float
    confirmed_at: int  # index of the candle that confirmed it (index + right)


@dataclass(frozen=True)
class Break:
    index: int  # candle whose close broke the swing
    kind: Literal["BOS", "CHOCH"]  # CHOCH: against the trend before it; BOS: with it
    direction: Direction
    level: float  # the swing price that was broken
    swing_index: int


@dataclass(frozen=True)
class FVG:
    index: int  # the middle candle of the three
    direction: Direction
    top: float
    bottom: float
    filled_at: int | None = None  # first later candle that traded through the whole gap

    @property
    def midpoint(self) -> float:
        """The 50% level (consequent encroachment): Entry 1 in the author's strategy."""
        return (self.top + self.bottom) / 2


@dataclass(frozen=True)
class OrderBlock:
    index: int  # the order-block candle
    direction: Direction  # bullish: a down candle before an up move that broke structure
    top: float
    bottom: float
    break_index: int

    @property
    def mean_threshold(self) -> float:
        """The 50% level of the block: Entry 2 in the author's strategy."""
        return (self.top + self.bottom) / 2


@dataclass(frozen=True)
class Sweep:
    index: int
    direction: Direction  # bullish: took sell-side liquidity below a swing low, closed back above
    level: float
    swing_index: int


def swings(candles: list[Candle], left: int = 2, right: int = 2) -> list[Swing]:
    """Candles whose high (low) is the strict extreme of `left` candles before and `right` after.

    Equal highs inside the window don't count, so a flat top isn't reported twice.
    """
    out: list[Swing] = []
    for i in range(left, len(candles) - right):
        window = candles[i - left : i + right + 1]
        others = window[:left] + window[left + 1 :]
        c = candles[i]
        if all(c.high > o.high for o in others):
            out.append(Swing(i, "high", c.high, i + right))
        if all(c.low < o.low for o in others):
            out.append(Swing(i, "low", c.low, i + right))
    return out


def structure_breaks(candles: list[Candle], swing_points: list[Swing] | None = None) -> list[Break]:
    """A close beyond the latest confirmed swing high (low) is a bullish (bearish) break.

    The first break in a direction against the current trend is a CHOCH; breaks in
    the same direction as the trend are BOS. Each swing can be broken only once.
    """
    swing_points = swing_points if swing_points is not None else swings(candles)
    by_confirmation: dict[int, list[Swing]] = {}
    for s in swing_points:
        by_confirmation.setdefault(s.confirmed_at, []).append(s)

    out: list[Break] = []
    last_high: Swing | None = None
    last_low: Swing | None = None
    trend: Direction | None = None
    for i, c in enumerate(candles):
        for s in by_confirmation.get(i - 1, []):  # known once its confirming candle has closed
            if s.kind == "high":
                last_high = s
            else:
                last_low = s
        if last_high is not None and c.close > last_high.price:
            out.append(Break(i, "CHOCH" if trend == "bearish" else "BOS", "bullish", last_high.price, last_high.index))
            trend, last_high = "bullish", None
        elif last_low is not None and c.close < last_low.price:
            out.append(Break(i, "CHOCH" if trend == "bullish" else "BOS", "bearish", last_low.price, last_low.index))
            trend, last_low = "bearish", None
    return out


def fair_value_gaps(candles: list[Candle], min_size: float = 0.0) -> list[FVG]:
    """Gaps between candle i-1 and candle i+1 that candle i's move left untraded.

    Bullish: candle i-1's high is below candle i+1's low. Bearish: the mirror.
    `filled_at` is the first later candle that traded through the whole gap.
    """
    out: list[FVG] = []
    for i in range(1, len(candles) - 1):
        before, after = candles[i - 1], candles[i + 1]
        if after.low - before.high > min_size:
            gap = FVG(i, "bullish", top=after.low, bottom=before.high)
        elif before.low - after.high > min_size:
            gap = FVG(i, "bearish", top=before.low, bottom=after.high)
        else:
            continue
        filled = next(
            (j for j in range(i + 2, len(candles))
             if (candles[j].low <= gap.bottom if gap.direction == "bullish" else candles[j].high >= gap.top)),
            None,
        )
        out.append(FVG(gap.index, gap.direction, gap.top, gap.bottom, filled))
    return out


def order_blocks(candles: list[Candle], breaks: list[Break] | None = None) -> list[OrderBlock]:
    """For each break, the last opposite candle at the start of the move that caused it.

    Bullish break: find the lowest low between the broken swing and the break, then
    the last down candle (close < open) at or before it. Bearish: the mirror.
    """
    breaks = breaks if breaks is not None else structure_breaks(candles)
    out: list[OrderBlock] = []
    for b in breaks:
        leg = range(b.swing_index, b.index + 1)
        if b.direction == "bullish":
            start = min(leg, key=lambda j: candles[j].low)
            opposite = (j for j in range(start, -1, -1) if candles[j].close < candles[j].open)
        else:
            start = max(leg, key=lambda j: candles[j].high)
            opposite = (j for j in range(start, -1, -1) if candles[j].close > candles[j].open)
        ob = next(opposite, None)
        if ob is None:
            continue
        out.append(OrderBlock(ob, b.direction, candles[ob].high, candles[ob].low, b.index))
    return out


def liquidity_sweeps(candles: list[Candle], swing_points: list[Swing] | None = None) -> list[Sweep]:
    """A candle that wicks beyond a confirmed swing but closes back on the other side.

    Bearish sweep: the high goes above a swing high, the close stays below it (buy
    stops taken). Bullish sweep: the mirror at a swing low. Each swing is swept once,
    and a swing that was broken by a close is gone.
    """
    swing_points = swing_points if swing_points is not None else swings(candles)
    by_confirmation: dict[int, list[Swing]] = {}
    for s in swing_points:
        by_confirmation.setdefault(s.confirmed_at, []).append(s)

    out: list[Sweep] = []
    highs: list[Swing] = []
    lows: list[Swing] = []
    for i, c in enumerate(candles):
        for s in by_confirmation.get(i - 1, []):
            (highs if s.kind == "high" else lows).append(s)
        for s in list(highs):
            if c.high > s.price:
                highs.remove(s)
                if c.close < s.price:
                    out.append(Sweep(i, "bearish", s.price, s.index))
        for s in list(lows):
            if c.low < s.price:
                lows.remove(s)
                if c.close > s.price:
                    out.append(Sweep(i, "bullish", s.price, s.index))
    return out


def gaps_in(fvgs: list[FVG], start: int, end: int, direction: Direction) -> list[FVG]:
    """FVGs of one direction whose middle candle is within [start, end]: the displacement test.

    The author's strategy only accepts a CHOCH whose move left a fair value gap.
    """
    return [g for g in fvgs if g.direction == direction and start <= g.index <= end]
