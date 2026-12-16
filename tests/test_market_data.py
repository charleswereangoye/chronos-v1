"""Symbols, position sizing in any market, and the price-data source (step D2)."""

import pytest
import requests

from agents.markets_agent import instruments, market_data
from agents.markets_agent.instruments import UnknownSymbol
from agents.markets_agent.market_data import Candle, SavedCandles, YahooFinance, parse_yahoo_chart, save_csv
from agents.markets_agent.regime_analyzer import RegimeAnalyzer
from agents.markets_agent.risk_guard import RiskGuard

RATES = {"JPYUSD": 1 / 150, "GBPUSD": 1.27, "EURUSD": 1.08}


def latest(symbol):
    return RATES.get(symbol)


# --- symbols ----------------------------------------------------------------------------

@pytest.mark.parametrize("raw, symbol", [
    ("xau/usd ", "XAUUSD"), ("eur_usd", "EURUSD"), ("gold", "XAUUSD"), ("", "XAUUSD"),
    ("btc", "BTCUSD"), ("spx", "US500"), ("gbp-jpy", "GBPJPY"),
])
def test_normalize(raw, symbol):
    assert instruments.normalize(raw) == symbol


def test_forex_pairs_need_no_config():
    eur = instruments.lookup("EURUSD")
    assert (eur.kind, eur.data, eur.quote, eur.pip, eur.contract, eur.decimals) == ("fx", "EURUSD=X", "USD", 0.0001, 100_000, 5)
    jpy = instruments.lookup("GBPJPY")
    assert (jpy.pip, jpy.quote, jpy.base, jpy.decimals) == (0.01, "JPY", "GBP", 3)


def test_configured_markets():
    gold = instruments.lookup("XAUUSD")
    assert (gold.kind, gold.data, gold.pip, gold.contract) == ("metal", "GC=F", 0.10, 100)
    assert instruments.lookup("GER40").quote == "EUR"
    assert instruments.lookup("BTCUSD").lot_step == 0.001


def test_unknown_symbols_are_refused_with_a_hint():
    for raw in ("FOOBAR", "AAPL", "USDUSD"):
        with pytest.raises(UnknownSymbol, match="markets.local.toml"):
            instruments.lookup(raw)


def test_local_file_overrides_a_spec(tmp_path, monkeypatch):
    local = tmp_path / "markets.local.toml"
    local.write_text('[account]\ncurrency = "EUR"\n[instruments.US500]\ncontract = 10\n[instruments.AAPL]\nkind = "stock"\ndata = "AAPL"\nquote = "USD"\npip = 0.01\ncontract = 1\n', encoding="utf-8")
    monkeypatch.setenv("CHRONOS_MARKETS_CONFIG", str(local))
    instruments.config.cache_clear()
    assert instruments.lookup("US500").contract == 10
    assert instruments.lookup("US500").data == "^GSPC"  # the rest is kept
    assert instruments.lookup("AAPL").kind == "stock"
    assert instruments.account_currency() == "EUR"


# --- pip value in the account currency ------------------------------------------------------

@pytest.mark.parametrize("pair, price, expected", [
    ("EURUSD", 1.08, 10.0),         # quote is the account currency
    ("XAUUSD", 2650.0, 10.0),       # 100 oz x $0.10
    ("USDJPY", 150.0, 1000 / 150),  # base is the account currency: the price converts
    ("GBPJPY", 190.0, 1000 / 150),  # regression: the old code used 190 as the yen rate
    ("EURGBP", 0.85, 10 * 1.27),    # GBP -> USD with GBPUSD
    ("GER40", 18000.0, 1.08),       # EUR index -> USD with EURUSD
    ("BTCUSD", 60000.0, 1.0),
])
def test_pip_value_per_lot_in_usd(pair, price, expected):
    _, value = RiskGuard.pip_value(pair, price, "USD", latest)
    assert value == pytest.approx(expected)


def test_pip_value_on_a_eur_account():
    _, value = RiskGuard.pip_value("EURUSD", 1.08, "EUR", latest)
    assert value == pytest.approx(10 / 1.08)


def test_risk_guard_sizes_a_cross_pair_correctly():
    guard = RiskGuard()
    # GBPJPY: 50 pip stop, $10,000 at 1% = $100; one pip on 1 lot = 1000 JPY = $6.67 -> 0.30 lots
    res = guard.validate_setup("BUY", 190.00, 189.50, 191.50, account_balance=10_000, pair="GBPJPY", account_currency="USD", latest_price=latest)
    assert res.is_approved and res.recommended_lots == 0.30
    assert res.actual_risk_dollars <= 100.0


def test_risk_guard_uses_the_lot_step():
    guard = RiskGuard()
    # BTC: $500 stop on $10,000 at 1% = $100 -> 0.2 BTC exactly, in 0.001 steps
    res = guard.validate_setup("BUY", 60_000, 59_500, 61_500, account_balance=10_000, pair="BTCUSD", account_currency="USD")
    assert res.recommended_lots == pytest.approx(0.2)


def test_risk_guard_refuses_what_it_cannot_size():
    guard = RiskGuard()
    unknown = guard.validate_setup("BUY", 10, 9, 13, pair="FOOBAR")
    assert not unknown.is_approved and "Cannot size FOOBAR" in unknown.rejection_reasons[0]
    no_rate = guard.validate_setup("BUY", 0.85, 0.845, 0.865, pair="EURGBP", account_currency="USD", latest_price=lambda s: None)
    assert not no_rate.is_approved and "GBPUSD" in no_rate.rejection_reasons[0]


# --- the data source --------------------------------------------------------------------------

YAHOO = {"chart": {"result": [{
    "timestamp": [1, 2, 3],
    "indicators": {"quote": [{"open": [1.0, None, 1.2], "high": [1.1, 1.2, 1.3], "low": [0.9, 1.0, 1.1], "close": [1.05, 1.1, 1.25], "volume": [10, None, None]}]},
}]}}


def test_parse_yahoo_skips_missing_prices():
    bars = parse_yahoo_chart(YAHOO)
    assert [b.timestamp for b in bars] == [1, 3]
    assert bars[1].volume == 0.0
    assert parse_yahoo_chart({"chart": {"result": None}}) == []


class Resp:
    def __init__(self, status, payload):
        self.status_code, self.payload = status, payload

    def json(self):
        return self.payload


def test_yahoo_asks_for_the_data_symbol(monkeypatch):
    seen = {}

    def get(url, params, headers, timeout):
        seen.update(url=url, params=params, timeout=timeout)
        return Resp(200, YAHOO)

    monkeypatch.setattr(requests, "get", get)
    bars = YahooFinance().candles(instruments.lookup("XAUUSD"), "15m", "2d")
    assert seen["url"].endswith("/GC=F") and seen["params"] == {"interval": "15m", "range": "2d"} and seen["timeout"]
    assert len(bars) == 2


@pytest.mark.parametrize("behaviour", ["raise", "http500", "bad_json"])
def test_yahoo_fails_closed(monkeypatch, behaviour):
    def get(url, params, headers, timeout):
        if behaviour == "raise":
            raise requests.ConnectionError("offline")
        if behaviour == "http500":
            return Resp(500, {})

        class Bad(Resp):
            def json(self):
                raise ValueError("not json")
        return Bad(200, None)

    monkeypatch.setattr(requests, "get", get)
    assert YahooFinance().candles(instruments.lookup("EURUSD"), "1h", "5d") == []


def test_yahoo_refuses_unknown_intervals():
    with pytest.raises(ValueError):
        YahooFinance().candles(instruments.lookup("EURUSD"), "4h", "5d")


def test_saved_candles_round_trip(tmp_path):
    bars = [Candle(1_700_000_000 + i * 300, 1.0 + i, 1.5 + i, 0.5 + i, 1.2 + i, 7.0) for i in range(3)]
    save_csv(bars, tmp_path / "EURUSD_5m.csv.gz")
    saved = SavedCandles(tmp_path)
    assert saved.candles(instruments.lookup("EURUSD"), "5m") == bars
    assert saved.candles(instruments.lookup("EURUSD"), "1h") == []


def test_regime_analyzer_reads_from_the_configured_source():
    class Fake:
        name = "fake"

        def __init__(self):
            self.asked = []

        def candles(self, inst, interval, lookback):
            self.asked.append((inst.symbol, interval, lookback))
            return []

        def last_price(self, symbol):
            return None

    fake = Fake()
    analyzer = RegimeAnalyzer(data=fake)
    assert analyzer.fetch_candles("eur/usd", "1h", "5d") == []
    assert fake.asked == [("EURUSD", "1h", "5d")]
    assert analyzer.fetch_candles("FOOBAR") == []  # unknown symbol: no request at all
    assert len(fake.asked) == 1


def test_unknown_source_is_a_clear_error(tmp_path, monkeypatch):
    local = tmp_path / "m.toml"
    local.write_text('[data]\nsources = ["bloomberg"]\n', encoding="utf-8")
    monkeypatch.setenv("CHRONOS_MARKETS_CONFIG", str(local))
    instruments.config.cache_clear()
    with pytest.raises(ValueError, match="bloomberg"):
        market_data.source()
