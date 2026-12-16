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

from agents.forex_agent import instruments
from agents.forex_agent.instruments import Instrument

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

    def last_price(self, symbol: str) -> float | None:
        """The latest price of any symbol (used for currency conversion); None if unknown."""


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


SOURCES = {"yahoo": YahooFinance}


def source() -> MarketData:
    name = instruments.config().data.source
    if name not in SOURCES:
        raise ValueError(f"Unknown market data source {name!r} in config/markets.toml; choose from {sorted(SOURCES)}")
    return SOURCES[name]()
