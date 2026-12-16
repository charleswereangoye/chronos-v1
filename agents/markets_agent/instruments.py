"""What each tradable symbol is, and how to size a position in it.

Settings come from config/markets.toml, overridden by config/markets.local.toml
(or the file named in CHRONOS_MARKETS_CONFIG). Forex pairs of two known
currencies need no entry: their specs follow the usual broker conventions.
"""

from __future__ import annotations

import os
import tomllib
from functools import cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent.parent.parent
CONFIG_PATH = ROOT / "config" / "markets.toml"
LOCAL_PATH = ROOT / "config" / "markets.local.toml"

CURRENCIES = frozenset(
    "USD EUR GBP JPY CHF CAD AUD NZD SEK NOK DKK SGD HKD ZAR MXN TRY PLN CZK HUF CNH KES".split()
)


class UnknownSymbol(ValueError):
    """The symbol isn't a forex pair of known currencies and has no entry in config/markets.toml."""


class Instrument(BaseModel):
    symbol: str
    kind: Literal["fx", "metal", "index", "crypto", "stock"]
    data: str  # the symbol the price source uses
    quote: str  # currency prices are quoted in
    pip: float = Field(gt=0)  # price step counted as one pip (or point)
    contract: float = Field(gt=0)  # units per 1.00 lot
    decimals: int = Field(default=5, ge=0, le=8)
    lot_step: float = Field(default=0.01, gt=0)
    twelvedata: str | None = None  # the symbol on Twelve Data, e.g. "XAU/USD" (None: not available there)

    @property
    def base(self) -> str | None:
        """Base currency of a forex pair (EUR in EURUSD); None for other kinds."""
        return self.symbol[:3] if self.kind == "fx" else None

    def pip_value_per_lot(self) -> float:
        """What a one-pip move is worth on 1.00 lot, in the quote currency."""
        return self.pip * self.contract

    def round_price(self, price: float) -> float:
        return round(price, self.decimals)


class Account(BaseModel):
    currency: str = "USD"


class DataConfig(BaseModel):
    source: str = "yahoo"  # one source (older settings)
    sources: list[str] = Field(default_factory=list)  # or several, tried in order

    def order(self) -> list[str]:
        return self.sources or [self.source]


class MarketsConfig(BaseModel):
    account: Account = Field(default_factory=Account)
    data: DataConfig = Field(default_factory=DataConfig)
    aliases: dict[str, str] = Field(default_factory=dict)
    instruments: dict[str, dict] = Field(default_factory=dict)


def _merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in override.items():
        out[key] = _merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


@cache
def config() -> MarketsConfig:
    with CONFIG_PATH.open("rb") as f:
        data = tomllib.load(f)
    local = Path(os.getenv("CHRONOS_MARKETS_CONFIG", "") or LOCAL_PATH)
    if local.is_file():
        with local.open("rb") as f:
            data = _merge(data, tomllib.load(f))
    return MarketsConfig(**data)


def normalize(raw: str | None) -> str:
    """'xau/usd ', 'eur_usd', 'gold' -> the canonical symbol. Empty means gold."""
    symbol = (raw or "").upper().replace("/", "").replace("_", "").replace("-", "").replace(" ", "").strip()
    if not symbol:
        return "XAUUSD"
    return config().aliases.get(symbol, symbol)


def _forex_pair(symbol: str) -> Instrument | None:
    if len(symbol) != 6 or symbol[:3] not in CURRENCIES or symbol[3:] not in CURRENCIES or symbol[:3] == symbol[3:]:
        return None
    jpy = symbol.endswith("JPY")
    return Instrument(
        symbol=symbol, kind="fx", data=f"{symbol}=X", quote=symbol[3:],
        pip=0.01 if jpy else 0.0001, contract=100_000, decimals=3 if jpy else 5,
        twelvedata=f"{symbol[:3]}/{symbol[3:]}",
    )


def lookup(raw: str) -> Instrument:
    """The instrument for a symbol. Raises UnknownSymbol if Chronos can't size it."""
    symbol = normalize(raw)
    entry = config().instruments.get(symbol)
    if entry is not None:
        defaults = _forex_pair(symbol)
        base = defaults.model_dump() if defaults else {}
        return Instrument(**{**base, **entry, "symbol": symbol})
    pair = _forex_pair(symbol)
    if pair is None:
        raise UnknownSymbol(
            f"{symbol} isn't a forex pair of known currencies and has no entry in config/markets.toml. "
            f"Add one (data symbol, quote currency, pip and contract size) in config/markets.local.toml."
        )
    return pair


def account_currency() -> str:
    return config().account.currency.upper()


def quote_to_account_rate(inst: Instrument, price: float, account: str, latest_price) -> float:
    """How many account-currency units one quote-currency unit is worth.

    ``price`` is the instrument's own current price. For a pair whose base is the
    account currency (USDJPY on a USD account) that price is the conversion, so no
    other lookup is needed. Otherwise ``latest_price(pair)`` is asked for the
    <quote><account> rate, e.g. GBPUSD for EURGBP on a USD account.
    """
    quote, account = inst.quote.upper(), account.upper()
    if quote == account:
        return 1.0
    if inst.base == account:
        return 1.0 / price
    pair = f"{quote}{account}"
    rate = float(latest_price(pair) or 0)
    if rate <= 0:
        raise ValueError(f"no price for {pair} to convert {quote} to {account}")
    return rate
