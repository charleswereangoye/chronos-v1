"""Where candles come from, behind one small interface so the source can be swapped.

- YahooFinance: free, no key; the default (config/markets.toml [data] source).
- SavedCandles: replays candles saved to CSV files; used by tests and for
  checking the detectors offline. Never used for live advice.

Every source fails closed: no candles rather than invented prices.
"""

from __future__ import annotations

import csv
import gzip
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import requests

from agents.markets_agent import instruments
from agents.markets_agent.instruments import Instrument

logger = logging.getLogger("MarketData")

INTERVALS = ("1m", "5m", "15m", "30m", "1h", "1d")
TIMEOUT = 8.0


@dataclass
class Candle:
    timestamp: int  # UTC seconds at the candle's open
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


class MarketData(Protocol):
    name: str

    def candles(self, inst: Instrument, interval: str, lookback: str) -> list[Candle]:
        """Candles oldest first; [] if the source has none. lookback like '2d' or '5d'."""
        ...

    def last_price(self, symbol: str) -> float | None:
        """The latest price of any symbol (used for currency conversion); None if unknown."""
        ...


def parse_yahoo_chart(payload: dict) -> list[Candle]:
    """Candles from a Yahoo chart API response; rows with a missing price are skipped."""
    results = (payload.get("chart") or {}).get("result") or []
    if not results:
        return []
    data = results[0]
    timestamps = data.get("timestamp") or []
    quote = ((data.get("indicators") or {}).get("quote") or [{}])[0]
    opens, highs, lows, closes = (quote.get(k) or [] for k in ("open", "high", "low", "close"))
    volumes = quote.get("volume") or []
    out = []
    for i, ts in enumerate(timestamps):
        try:
            o, h, lo, c = opens[i], highs[i], lows[i], closes[i]
        except IndexError:
            break
        if None in (o, h, lo, c):
            continue
        v = volumes[i] if i < len(volumes) and volumes[i] is not None else 0.0
        out.append(Candle(int(ts), float(o), float(h), float(lo), float(c), float(v)))
    return out


class YahooFinance:
    name = "yahoo"
    URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
    HEADERS = {"User-Agent": "Mozilla/5.0 (Chronos market data)"}

    def _get(self, ticker: str, interval: str, lookback: str) -> list[Candle]:
        if interval not in INTERVALS:
            raise ValueError(f"interval must be one of {INTERVALS}, not {interval!r}")
        try:
            resp = requests.get(
                self.URL.format(ticker=ticker), params={"interval": interval, "range": lookback},
                headers=self.HEADERS, timeout=TIMEOUT,
            )
        except requests.RequestException as e:
            logger.warning("Yahoo request for %s %s failed: %s", ticker, interval, e)
            return []
        if resp.status_code != 200:
            logger.warning("Yahoo returned HTTP %s for %s %s", resp.status_code, ticker, interval)
            return []
        try:
            return parse_yahoo_chart(resp.json())
        except ValueError as e:
            logger.warning("Yahoo sent an unreadable answer for %s: %s", ticker, e)
            return []

    def candles(self, inst: Instrument, interval: str, lookback: str) -> list[Candle]:
        return self._get(inst.data, interval, lookback)

    def last_price(self, symbol: str) -> float | None:
        try:
            ticker = instruments.lookup(symbol).data
        except instruments.UnknownSymbol:
            ticker = symbol
        bars = self._get(ticker, "1h", "1d")
        return bars[-1].close if bars else None


class SavedCandles:
    """Candles from files named <SYMBOL>_<interval>.csv(.gz) in a folder (timestamp,open,high,low,close,volume)."""

    name = "saved"

    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def _path(self, symbol: str, interval: str) -> Path | None:
        for suffix in (".csv.gz", ".csv"):
            path = self.folder / f"{symbol}_{interval}{suffix}"
            if path.is_file():
                return path
        return None

    def candles(self, inst: Instrument, interval: str, lookback: str = "") -> list[Candle]:
        path = self._path(inst.symbol, interval)
        if path is None:
            return []
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8", newline="") as f:
            return [
                Candle(int(r["timestamp"]), float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]), float(r.get("volume") or 0))
                for r in csv.DictReader(f)
            ]

    def last_price(self, symbol: str) -> float | None:
        bars = self.candles(instruments.lookup(symbol), "1h")
        return bars[-1].close if bars else None


def save_csv(candles: list[Candle], path: Path) -> None:
    """Write candles in the SavedCandles format (gzip if the name ends in .gz)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "wt", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["timestamp", "open", "high", "low", "close", "volume"])
        for c in candles:
            w.writerow([c.timestamp, repr(c.open), repr(c.high), repr(c.low), repr(c.close), repr(c.volume)])


class TwelveData:
    """Spot prices from Twelve Data (https://twelvedata.com): XAU/USD, forex and crypto.

    Needs TWELVEDATA_API_KEY in .env. The free plan allows 8 requests a minute and 800 a
    day; a scan needs at most 3, and the candle cache keeps a day of scans near 150.
    Requests above 8 a minute wait for the window instead of failing.
    """

    name = "twelvedata"
    URL = "https://api.twelvedata.com/time_series"
    INTERVALS = {"1m": "1min", "5m": "5min", "15m": "15min", "30m": "30min", "1h": "1h", "1d": "1day"}
    # Candles asked for per interval: enough for the strategy, small to download
    OUTPUT = {"1m": 300, "5m": 200, "15m": 300, "30m": 300, "1h": 300, "1d": 200}
    PER_MINUTE = 8

    def __init__(self, api_key: str | None = None, clock=None, sleep=None):
        import os
        import time
        from collections import deque

        self.api_key = api_key if api_key is not None else os.getenv("TWELVEDATA_API_KEY", "").strip()
        self._clock, self._sleep = clock or time.monotonic, sleep or time.sleep
        self._recent: deque[float] = deque()

    def available(self) -> bool:
        return bool(self.api_key)

    def _wait_for_slot(self) -> None:
        now = self._clock()
        while self._recent and now - self._recent[0] >= 60:
            self._recent.popleft()
        if len(self._recent) >= self.PER_MINUTE:
            self._sleep(60 - (now - self._recent[0]) + 0.5)
            self._recent.popleft()
        self._recent.append(self._clock())

    def symbol_for(self, inst: Instrument) -> str | None:
        return inst.twelvedata

    def candles(self, inst: Instrument, interval: str, lookback: str = "") -> list[Candle]:
        symbol = self.symbol_for(inst)
        if not self.available() or not symbol or interval not in self.INTERVALS:
            return []
        self._wait_for_slot()
        params = {"symbol": symbol, "interval": self.INTERVALS[interval], "outputsize": self.OUTPUT[interval],
                  "timezone": "UTC", "order": "ASC", "apikey": self.api_key}
        try:
            resp = requests.get(self.URL, params=params, timeout=TIMEOUT)
            data = resp.json()
        except (requests.RequestException, ValueError) as e:
            logger.warning("Twelve Data request for %s %s failed: %s", symbol, interval, type(e).__name__)  # no key in logs
            return []
        if resp.status_code != 200 or data.get("status") == "error":
            logger.warning("Twelve Data refused %s %s: %s", symbol, interval, str(data.get("message", resp.status_code))[:160])
            return []
        return parse_twelvedata(data)

    def last_price(self, symbol: str) -> float | None:
        try:
            inst = instruments.lookup(symbol)
        except instruments.UnknownSymbol:
            return None
        bars = self.candles(inst, "1h")
        return bars[-1].close if bars else None


def parse_twelvedata(payload: dict) -> list[Candle]:
    from datetime import UTC, datetime

    out = []
    for row in payload.get("values") or []:
        try:
            ts = datetime.strptime(row["datetime"], "%Y-%m-%d %H:%M:%S" if " " in row["datetime"] else "%Y-%m-%d")
            out.append(Candle(int(ts.replace(tzinfo=UTC).timestamp()), float(row["open"]), float(row["high"]),
                              float(row["low"]), float(row["close"]), float(row.get("volume") or 0)))
        except (KeyError, ValueError):
            continue
    return sorted(out, key=lambda c: c.timestamp)


class Chain:
    """Try each source in order; the first one with candles wins. Remembers which one that was."""

    def __init__(self, sources: list):
        self.sources = sources
        self.name = "+".join(s.name for s in sources)
        self.used: dict[tuple[str, str], str] = {}

    def candles(self, inst: Instrument, interval: str, lookback: str) -> list[Candle]:
        for src in self.sources:
            bars = src.candles(inst, interval, lookback)
            if bars:
                self.used[(inst.symbol, interval)] = src.name
                return bars
        return []

    def last_price(self, symbol: str) -> float | None:
        for src in self.sources:
            price = src.last_price(symbol)
            if price:
                return price
        return None

    def used_for(self, symbol: str) -> list[str]:
        return sorted({name for (sym, _), name in self.used.items() if sym == symbol})


SOURCES = {"yahoo": YahooFinance, "twelvedata": TwelveData}
LABELS = {"yahoo": "Yahoo Finance (gold: COMEX futures)", "twelvedata": "Twelve Data (spot)", "saved": "saved candles"}


def source() -> MarketData:
    """The configured sources in order (config/markets.toml [data] sources). A source that
    isn't set up (no key) is skipped, so the chain falls back to the next one."""
    names = instruments.config().data.order()
    unknown = [n for n in names if n not in SOURCES]
    if unknown:
        raise ValueError(f"Unknown market data source {unknown[0]!r} in config/markets.toml; choose from {sorted(SOURCES)}")
    chosen = [SOURCES[n]() for n in names]
    chosen = [s for s in chosen if getattr(s, "available", lambda: True)()] or [YahooFinance()]
    return chosen[0] if len(chosen) == 1 else Chain(chosen)


# --- what a scan fetches, and a small cache so frequent scans download less -------------------

# Timeframe -> (interval to fetch, how far back, seconds to keep it). 4h is built from 1h.
FETCH = {
    "5m": ("5m", "1d", 60),
    "15m": ("15m", "5d", 600),
    "30m": ("30m", "5d", 900),
    "1h": ("1h", "1mo", 1800),
    "1d": ("1d", "6mo", 6 * 3600),
}
_cache: dict[tuple[str, str, str], tuple[float, list[Candle]]] = {}


def resample(candles: list[Candle], seconds: int) -> list[Candle]:
    """Merge candles into bars of `seconds`, aligned to UTC (4h bars start at 00:00, 04:00, ...)."""
    out: list[Candle] = []
    for c in candles:
        start = c.timestamp - c.timestamp % seconds
        if out and out[-1].timestamp == start:
            last = out[-1]
            out[-1] = Candle(start, last.open, max(last.high, c.high), min(last.low, c.low), c.close, last.volume + c.volume)
        else:
            out.append(Candle(start, c.open, c.high, c.low, c.close, c.volume))
    return out


def fetch_timeframes(source: MarketData, inst: Instrument, timeframes: list[str], now: float | None = None) -> dict[str, list[Candle]]:
    """Candles for each timeframe a strategy needs; [] for one the source couldn't give."""
    import time

    now = time.monotonic() if now is None else now
    out: dict[str, list[Candle]] = {}

    def get(interval: str, lookback: str, ttl: int) -> list[Candle]:
        key = (getattr(source, "name", "?"), inst.symbol, interval)
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
        bars = source.candles(inst, interval, lookback)
        if bars:  # never cache a failure: the next scan tries again
            _cache[key] = (now, bars)
        return bars

    for tf in timeframes:
        if tf == "4h":
            interval, lookback, ttl = FETCH["1h"]
            out[tf] = resample(get(interval, lookback, ttl), 4 * 3600)
        elif tf in FETCH:
            out[tf] = get(*FETCH[tf])
        else:
            raise ValueError(f"timeframe {tf!r} isn't supported; use one of {sorted([*FETCH, '4h'])}")
    return out


def clear_cache() -> None:
    _cache.clear()
