"""The strategy engine: detected patterns + the user's settings -> a trade setup.

Given candles for each timeframe, `evaluate` either returns a Setup (direction,
entries, stop, targets, and the evidence behind them) or a NoSetup with the
reason in plain words. Every price comes from the candles and the detectors; the
LLM only explains the result.

The default settings (config/strategy.example.toml) are the author's model:
1. The bias timeframe's latest break of structure gives the direction; the
   confirm timeframe must not disagree.
2. On the entry timeframe: a liquidity sweep, then a CHOCH in the bias direction
   whose move left a fair value gap (displacement), within the last few hours.
3. The sweep reached a higher-timeframe order block or gap.
4. Entry 1 at the gap's 50% level, Entry 2 at the order block's 50% level if it is
   deeper; stop beyond the sweep's wick plus a buffer; target 1 at a fixed reward
   to risk; target 2 at the nearest untaken swing (liquidity) beyond target 1.
5. Reward to risk on target 2, from the average entry, must reach the minimum.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from agents.markets_agent import detectors as det
from agents.markets_agent.instruments import Instrument
from agents.markets_agent.market_data import Candle

ROOT = Path(__file__).resolve().parent.parent.parent
EXAMPLE_PATH = ROOT / "config" / "strategy.example.toml"
USER_PATH = ROOT / "config" / "strategy.toml"


# --- settings ---------------------------------------------------------------------------------

class Timeframes(BaseModel):
    bias: str = "1h"
    confirm: str = "4h"
    zones: list[str] = Field(default_factory=lambda: ["15m", "1h"])
    entry: str = "5m"


class Trigger(BaseModel):
    require_sweep: bool = True
    require_displacement_gap: bool = True
    require_zone: bool = True
    max_age: int = Field(default=36, ge=1)
    sweep_lookback: int = Field(default=24, ge=1)


class Levels(BaseModel):
    entries: Literal["gap_and_block", "gap", "block"] = "gap_and_block"
    stop_buffer_pips: float = Field(default=5, ge=0)
    target_1_rr: float = Field(default=1.0, gt=0)
    target_2: Literal["liquidity"] = "liquidity"


class Risk(BaseModel):
    max_risk_pct: float = Field(default=1.0, gt=0)
    min_final_rr: float = Field(default=2.0, gt=0)


DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


class Schedule(BaseModel):
    """When the scheduler scans by itself. Manual scans ignore it."""

    symbols: list[str] = Field(default_factory=lambda: ["XAUUSD"])
    windows_utc: list[str] = Field(default_factory=lambda: ["07:00-10:00", "12:30-15:30"])
    days: list[Literal["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]] = Field(default_factory=lambda: list(DAYS[:5]))

    @staticmethod
    def _minutes(hhmm: str) -> int:
        h, m = hhmm.strip().split(":")
        if not (0 <= int(h) <= 24 and 0 <= int(m) < 60):
            raise ValueError(f"bad time {hhmm!r}")
        return int(h) * 60 + int(m)

    def windows(self) -> list[tuple[int, int]]:
        """(start, end) in minutes after 00:00 UTC; end is exclusive."""
        out = []
        for w in self.windows_utc:
            start, _, end = w.partition("-")
            a, b = self._minutes(start), self._minutes(end)
            if a >= b:
                raise ValueError(f"window {w!r}: the start must be before the end (UTC, same day)")
            out.append((a, b))
        return out

    def is_open(self, when) -> bool:
        """Is `when` (an aware datetime) inside a scan window on a scan day?"""
        from datetime import UTC

        when = when.astimezone(UTC)
        if DAYS[when.weekday()] not in self.days:
            return False
        minute = when.hour * 60 + when.minute
        return any(a <= minute < b for a, b in self.windows())


class StrategyConfig(BaseModel):
    name: str = "Unnamed strategy"
    timeframes: Timeframes = Field(default_factory=Timeframes)
    trigger: Trigger = Field(default_factory=Trigger)
    levels: Levels = Field(default_factory=Levels)
    risk: Risk = Field(default_factory=Risk)
    schedule: Schedule = Field(default_factory=Schedule)

    def needed_timeframes(self) -> list[str]:
        tfs = [self.timeframes.entry, self.timeframes.bias, *self.timeframes.zones]
        if self.timeframes.confirm:
            tfs.append(self.timeframes.confirm)
        return list(dict.fromkeys(tfs))


@cache
def load_strategy() -> StrategyConfig:
    """$CHRONOS_STRATEGY, else config/strategy.toml, else the shipped example."""
    env = os.getenv("CHRONOS_STRATEGY", "").strip()
    path = Path(env) if env else (USER_PATH if USER_PATH.is_file() else EXAMPLE_PATH)
    with path.open("rb") as f:
        return StrategyConfig(**tomllib.load(f))


# --- results ---------------------------------------------------------------------------------

Direction = Literal["bullish", "bearish"]
Status = Literal["waiting", "entry_1_filled", "entries_filled"]


@dataclass
class Setup:
    symbol: str
    direction: Direction
    entry_1: float
    entry_2: float | None
    stop: float
    target_1: float
    target_2: float
    final_rr: float
    status: Status
    evidence: dict[str, Any] = field(default_factory=dict)

    @property
    def entries(self) -> list[float]:
        return [self.entry_1] + ([self.entry_2] if self.entry_2 is not None else [])

    @property
    def average_entry(self) -> float:
        return sum(self.entries) / len(self.entries)


@dataclass
class NoSetup:
    reason: str
    bias: Direction | None = None


# --- helpers -----------------------------------------------------------------------------------

def last_break_direction(candles: list[Candle]) -> Direction | None:
    breaks = det.structure_breaks(candles)
    return breaks[-1].direction if breaks else None


def _when(candles: list[Candle], index: int) -> int:
    return candles[index].timestamp


def _untaken_liquidity(candles: list[Candle], beyond: float, bull: bool) -> float | None:
    """The nearest swing beyond a price that no later candle has traded through."""
    best = None
    for s in det.swings(candles):
        if s.kind != ("high" if bull else "low"):
            continue
        if (s.price <= beyond) if bull else (s.price >= beyond):
            continue
        later = candles[s.index + 1 :]
        taken = any(c.high > s.price for c in later) if bull else any(c.low < s.price for c in later)
        if taken:
            continue
        if best is None or (s.price < best if bull else s.price > best):
            best = s.price
    return best


def _zone_at(candles: dict[str, list[Candle]], tfs: list[str], price: float, before_ts: int, direction: Direction):
    """A higher-timeframe order block or gap of the bias direction containing `price`, formed before `before_ts`."""
    for tf in tfs:
        bars = candles.get(tf) or []
        zones = [(f"{tf} order block", o.bottom, o.top, o.index) for o in det.order_blocks(bars) if o.direction == direction]
        zones += [(f"{tf} fair value gap", g.bottom, g.top, g.index) for g in det.fair_value_gaps(bars) if g.direction == direction]
        for label, bottom, top, index in reversed(zones):
            if bars[index].timestamp < before_ts and bottom <= price <= top:
                return {"label": label, "bottom": bottom, "top": top, "time": bars[index].timestamp}
    return None


# --- the engine ---------------------------------------------------------------------------------

def evaluate(inst: Instrument, candles: dict[str, list[Candle]], cfg: StrategyConfig | None = None) -> Setup | NoSetup:
    cfg = cfg or load_strategy()
    tf, trig, lv = cfg.timeframes, cfg.trigger, cfg.levels
    entry = candles.get(tf.entry) or []
    if len(entry) < 20:
        return NoSetup(f"not enough {tf.entry} candles to analyse")

    # 1. Direction
    bias = last_break_direction(candles.get(tf.bias) or [])
    if bias is None:
        return NoSetup(f"no break of structure on {tf.bias} yet, so no direction")
    if tf.confirm:
        confirm = last_break_direction(candles.get(tf.confirm) or [])
        if confirm is not None and confirm != bias:
            return NoSetup(f"{tf.bias} is {bias} but {tf.confirm} is {confirm}: timeframes disagree", bias)
    bull = bias == "bullish"
    now = len(entry) - 1

    # 2. Trigger: the latest CHOCH in the bias direction, recent, not reversed since
    breaks = det.structure_breaks(entry)
    chochs = [b for b in breaks if b.kind == "CHOCH" and b.direction == bias and b.index >= now - trig.max_age]
    if not chochs:
        return NoSetup(f"{bias} bias; waiting for a {tf.entry} change of character in that direction", bias)
    choch = chochs[-1]
    if any(b.index > choch.index and b.direction != bias for b in breaks):
        return NoSetup(f"the {tf.entry} structure turned against the {bias} bias after the CHOCH", bias)

    sweeps = [
        s for s in det.liquidity_sweeps(entry)
        if s.direction == bias and choch.index - trig.sweep_lookback <= s.index < choch.index
    ]
    sweep = sweeps[-1] if sweeps else None
    if trig.require_sweep and sweep is None:
        return NoSetup(f"{tf.entry} CHOCH without a liquidity sweep before it", bias)

    leg = range(sweep.index if sweep else choch.swing_index, choch.index + 1)
    ext_index = min(leg, key=lambda j: entry[j].low) if bull else max(leg, key=lambda j: entry[j].high)
    extreme = entry[ext_index].low if bull else entry[ext_index].high

    gaps = det.gaps_in(det.fair_value_gaps(entry), ext_index, choch.index + 1, bias)
    gap = gaps[-1] if gaps else None
    if trig.require_displacement_gap and gap is None:
        return NoSetup(f"{tf.entry} CHOCH without displacement (its move left no fair value gap)", bias)
    blocks = det.order_blocks(entry, [choch])
    block = blocks[0] if blocks else None

    zone = None
    if trig.require_zone:
        zone = _zone_at(candles, tf.zones, extreme, _when(entry, ext_index), bias)
        if zone is None:
            return NoSetup(f"the sweep didn't reach a {' or '.join(tf.zones)} order block or gap", bias)

    # 3. Levels
    pip = inst.pip
    stop = extreme - lv.stop_buffer_pips * pip if bull else extreme + lv.stop_buffer_pips * pip

    def deeper(a: float, b: float) -> bool:  # a is a better (deeper) entry than b
        return a < b if bull else a > b

    def beyond_stop(price: float) -> bool:
        return price > stop if bull else price < stop

    gap_level = gap.midpoint if gap else None
    block_level = block.mean_threshold if block else None
    if lv.entries == "gap":
        entry_1, entry_2 = gap_level, None
    elif lv.entries == "block":
        entry_1, entry_2 = block_level, None
    else:
        entry_1 = gap_level if gap_level is not None else block_level
        entry_2 = block_level if (gap_level is not None and block_level is not None and deeper(block_level, gap_level)) else None
    if entry_1 is None:
        return NoSetup(f"no {lv.entries.replace('_', ' and ')} level for an entry", bias)
    if entry_2 is not None and not beyond_stop(entry_2):
        entry_2 = None
    if not beyond_stop(entry_1):
        return NoSetup("the entry would be beyond the stop", bias)

    risk_1 = abs(entry_1 - stop)
    target_1 = entry_1 + lv.target_1_rr * risk_1 if bull else entry_1 - lv.target_1_rr * risk_1
    target_2 = _untaken_liquidity(candles.get(tf.bias) or [], target_1, bull)
    source = tf.bias
    if target_2 is None:
        target_2, source = _untaken_liquidity(entry, target_1, bull), tf.entry
    if target_2 is None:
        return NoSetup("no untaken liquidity beyond target 1 to aim target 2 at", bias)

    r = inst.round_price  # every level is a real price by now; only entry 2 may be absent
    entry_1, stop, target_1, target_2 = r(entry_1), r(stop), r(target_1), r(target_2)
    entry_2 = r(entry_2) if entry_2 is not None else None
    entries = [entry_1] + ([entry_2] if entry_2 is not None else [])
    average = sum(entries) / len(entries)
    final_rr = abs(target_2 - average) / abs(average - stop)
    if final_rr + 1e-9 < cfg.risk.min_final_rr:
        return NoSetup(f"target 2 gives only 1:{final_rr:.2f}; the strategy needs 1:{cfg.risk.min_final_rr:g}", bias)

    # 4. What price has done since the CHOCH
    after = entry[choch.index + 1 :]

    def reached(price: float, against: bool) -> bool:
        """Did any later candle trade to `price`? against=True: in the stop's direction."""
        down = bull == against
        return any(c.low <= price for c in after) if down else any(c.high >= price for c in after)

    if reached(stop, against=True):
        return NoSetup("invalidated: price already hit the stop after the CHOCH", bias)
    filled_1 = reached(entry_1, against=True)
    if reached(target_1, against=False) and not filled_1:
        return NoSetup("missed: price reached target 1 without coming back to the entry", bias)
    if filled_1 and reached(target_2, against=False):
        return NoSetup("already played out: price reached target 2", bias)
    filled_2 = entry_2 is not None and reached(entry_2, against=True)
    status: Status = "entries_filled" if filled_2 else ("entry_1_filled" if filled_1 else "waiting")

    # Every price is rounded to the symbol's decimals: the card and the LLM's facts
    # must show 44219.71, not the feed's raw 44219.7109375
    if zone:
        zone = {**zone, "bottom": r(zone["bottom"]), "top": r(zone["top"])}
    evidence: dict[str, Any] = {
        "strategy": cfg.name,
        "bias_timeframe": tf.bias,
        "entry_timeframe": tf.entry,
        "choch": {"time": _when(entry, choch.index), "level": r(choch.level)},
        "sweep": {"time": _when(entry, sweep.index), "level": r(sweep.level)} if sweep else None,
        "extreme": r(extreme),
        "gap": {"top": r(gap.top), "bottom": r(gap.bottom), "time": _when(entry, gap.index)} if gap else None,
        "block": {"top": r(block.top), "bottom": r(block.bottom), "time": _when(entry, block.index)} if block else None,
        "zone": zone,
        "target_2_from": f"{source} swing",
        "price": r(entry[now].close),
    }
    return Setup(inst.symbol, bias, entry_1, entry_2, stop, target_1, target_2, round(final_rr, 2), status, evidence)
