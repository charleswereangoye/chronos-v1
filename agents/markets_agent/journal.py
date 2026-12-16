"""What happened to a setup after it was shown, worked out from the candles that followed.

`replay` follows the author's trade management (config/strategy.example.toml):
- Limit entries: an entry fills when price trades back to it.
- Entry 1 closes at target 1 (or at the stop).
- When target 1 is reached, entry 2's stop moves to its entry (break-even) and it
  runs to target 2. With a single entry, half closes at target 1 and the other half
  runs to target 2 with the stop at break-even.
- A setup whose entries never filled within the idea's lifetime expires, and one
  that reached target 1 without a fill was missed: neither counts as a trade.
- Inside one candle the stop is assumed to come first (we can't see the order of
  ticks inside a candle, so the cautious reading wins).

Results are in R: 1R is the full planned risk of the setup (both entries).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from agents.markets_agent.market_data import Candle

Outcome = Literal["open", "expired", "missed", "win", "partial_win", "breakeven", "loss"]


@dataclass
class Replay:
    outcome: Outcome
    r: float = 0.0  # result in R; 0 for anything that wasn't a trade
    filled: list[int] = field(default_factory=list)  # 1-based entries that filled
    closed_at: int | None = None  # timestamp of the candle that closed the trade


def _leg(entry: float, stop: float, exit_: float, bull: bool) -> float:
    """Result of one entry in units of that entry's own risk."""
    risk = (entry - stop) if bull else (stop - entry)
    move = (exit_ - entry) if bull else (entry - exit_)
    return move / risk if risk > 0 else 0.0


def replay(
    direction: str,
    entry_1: float,
    entry_2: float | None,
    stop: float,
    target_1: float,
    target_2: float,
    candles: list[Candle],
    expires_after: int,
) -> Replay:
    """Follow the setup through `candles` (only those after it was shown).

    `expires_after` is the timestamp after which unfilled entries are cancelled.
    """
    bull = direction.lower() in ("bullish", "buy", "long")
    entries = [entry_1] + ([entry_2] if entry_2 is not None else [])
    share = 1.0 / len(entries)  # each entry carries an equal part of the risk

    def touched(c: Candle, price: float, toward_stop: bool) -> bool:
        down = bull == toward_stop  # for a long, the stop side is down
        return c.low <= price if down else c.high >= price

    filled: list[int] = []
    open_legs: dict[int, float] = {}  # entry number -> its stop now
    t1_done = False
    result = 0.0

    for c in candles:
        if not filled and c.timestamp > expires_after:
            return Replay("expired")
        if not filled and touched(c, target_1, toward_stop=False) and not touched(c, entry_1, toward_stop=True):
            return Replay("missed")

        for n, price in enumerate(entries, start=1):
            if n not in filled and not t1_done and touched(c, price, toward_stop=True):
                filled.append(n)
                open_legs[n] = stop

        # Stop first: the cautious reading of a candle that touched both sides
        for n in list(open_legs):
            if touched(c, open_legs[n], toward_stop=True):
                result += share * _leg(entries[n - 1], stop, open_legs[n], bull)
                del open_legs[n]
        if filled and not open_legs:
            return _finish(result, filled, c.timestamp)

        if not t1_done and filled and touched(c, target_1, toward_stop=False):
            t1_done = True
            if len(entries) == 2:
                if 1 in open_legs:
                    result += share * _leg(entries[0], stop, target_1, bull)
                    del open_legs[1]
                if 2 in open_legs:
                    open_legs[2] = entries[1]  # break-even
            else:
                result += share * 0.5 * _leg(entries[0], stop, target_1, bull)
                open_legs[1] = entries[0]  # the other half runs at break-even
                share *= 0.5

        if t1_done:
            for n in list(open_legs):
                if touched(c, target_2, toward_stop=False):
                    result += share * _leg(entries[n - 1], stop, target_2, bull)
                    del open_legs[n]
            if not open_legs:
                return _finish(result, filled, c.timestamp)

    return Replay("open", round(result, 2), filled)


def _finish(r: float, filled: list[int], ts: int) -> Replay:
    r = round(r, 2)
    if r < 0:
        outcome: Outcome = "loss"
    elif r == 0:
        outcome = "breakeven"
    else:
        outcome = "win" if r >= 1 else "partial_win"
    return Replay(outcome, r, filled, ts)
