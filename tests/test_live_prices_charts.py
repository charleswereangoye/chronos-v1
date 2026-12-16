"""Spot prices from Twelve Data (with Yahoo behind it) and chart images of each scan."""

import json

import pytest
import requests

from agents.markets_agent import chart, instruments, market_data
from agents.markets_agent.market_data import Candle, Chain, TwelveData, YahooFinance, parse_twelvedata

TD_OK = {"status": "ok", "values": [
    {"datetime": "2026-12-17 08:05:00", "open": "2650.1", "high": "2651.0", "low": "2649.5", "close": "2650.7"},
    {"datetime": "2026-12-17 08:00:00", "open": "2649.0", "high": "2650.4", "low": "2648.8", "close": "2650.1"},
]}


class Resp:
    def __init__(self, status, payload):
        self.status_code, self.payload = status, payload

    def json(self):
        return self.payload


# --- Twelve Data ------------------------------------------------------------------------------

def test_parse_sorts_oldest_first_in_utc():
    bars = parse_twelvedata(TD_OK)
    assert [b.close for b in bars] == [2650.1, 2650.7]
    assert bars[0].timestamp == 1797494400  # 2026-12-17 08:00:00 UTC


def test_asks_for_spot_gold_with_the_key(monkeypatch):
    seen = {}

    def get(url, params, timeout):
        seen.update(url=url, params=params)
        return Resp(200, TD_OK)

    monkeypatch.setattr(requests, "get", get)
    bars = TwelveData(api_key="k").candles(instruments.lookup("XAUUSD"), "5m")
    assert seen["params"]["symbol"] == "XAU/USD" and seen["params"]["interval"] == "5min" and seen["params"]["apikey"] == "k"
    assert seen["params"]["outputsize"] == 200 and len(bars) == 2


def test_forex_pairs_get_their_symbol_and_indices_have_none():
    assert instruments.lookup("EURUSD").twelvedata == "EUR/USD"
    assert instruments.lookup("BTCUSD").twelvedata == "BTC/USD"
    assert instruments.lookup("US500").twelvedata is None


@pytest.mark.parametrize("status, payload", [
    (200, {"status": "error", "code": 429, "message": "You have run out of API credits"}),
    (401, {"status": "error", "message": "invalid api key"}),
])
def test_errors_mean_no_candles(monkeypatch, status, payload):
    monkeypatch.setattr(requests, "get", lambda url, params, timeout: Resp(status, payload))
    assert TwelveData(api_key="k").candles(instruments.lookup("XAUUSD"), "5m") == []


def test_no_key_or_no_symbol_makes_no_request(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda *a, **k: pytest.fail("no request expected"))
    assert TwelveData(api_key="").candles(instruments.lookup("XAUUSD"), "5m") == []
    assert TwelveData(api_key="k").candles(instruments.lookup("US500"), "5m") == []


def test_stays_under_8_requests_a_minute(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda url, params, timeout: Resp(200, TD_OK))
    t, slept = [0.0], []
    td = TwelveData(api_key="k", clock=lambda: t[0], sleep=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)))
    for _ in range(9):
        td.candles(instruments.lookup("EURUSD"), "5m")
    assert len(slept) == 1 and 59 < slept[0] <= 61  # the 9th waited for the window


# --- sources in order ----------------------------------------------------------------------------

def test_chain_falls_back_and_remembers_which_source_answered():
    class Empty:
        name = "twelvedata"

        def candles(self, inst, interval, lookback):
            return []

        def last_price(self, s):
            return None

    class Full(Empty):
        name = "yahoo"

        def candles(self, inst, interval, lookback):
            return [Candle(1, 1, 1, 1, 1)]

    chain = Chain([Empty(), Full()])
    assert chain.candles(instruments.lookup("US500"), "5m", "1d")
    assert chain.used_for("US500") == ["yahoo"]


def test_without_a_key_only_yahoo_is_used(monkeypatch):
    monkeypatch.delenv("TWELVEDATA_API_KEY", raising=False)
    assert isinstance(market_data.source(), YahooFinance)
    monkeypatch.setenv("TWELVEDATA_API_KEY", "k")
    src = market_data.source()
    assert isinstance(src, Chain) and [s.name for s in src.sources] == ["twelvedata", "yahoo"]


# --- charts -------------------------------------------------------------------------------------

SETUP = {
    "pair": "XAUUSD", "market_bias": "BULLISH",
    "key_levels": {"entry_1_aggressive_fvg": 107.6, "entry_2_extreme_ob": 107.3, "stop_loss": 104.0, "target_1": 111.2, "target_2": 116.5},
    "evidence": {"sweep": {"time": 1_800_006_300, "level": 105.5}, "choch": {"time": 1_800_006_900, "level": 110.5},
                 "gap": {"top": 108.0, "bottom": 107.2}, "block": {"top": 110.1, "bottom": 104.5}},
}


def test_lines_and_markers_come_from_the_plan_and_evidence():
    titles = [(line["title"], line["price"]) for line in chart.lines_for(SETUP)]
    assert ("Entry 1", 107.6) in titles and ("Stop", 104.0) in titles and ("Target 2", 116.5) in titles
    assert ("FVG", 108.0) in titles and ("OB", 110.1) in titles
    marks = chart.markers_for(SETUP, first_ts=0)
    assert [m["text"] for m in marks] == ["Sweep", "CHOCH"] and marks[0]["shape"] == "arrowUp"
    assert chart.lines_for({"pair": "X"}) == []  # no setup: candles only


def test_html_is_self_contained():
    candles = [Candle(1_800_000_000 + i * 300, 100 + i, 101 + i, 99 + i, 100.5 + i) for i in range(200)]
    html = chart.build_html(candles, SETUP, "XAUUSD 5m", decimals=2)
    payload = json.loads(html.split("const P = ", 1)[1].split(";\n", 1)[0])
    assert len(payload["candles"]) == chart.CANDLES_SHOWN and payload["precision"] == 2
    assert "LightweightCharts" in html and "http" not in html.split("<script>")[2]  # no network in our script
    assert "cdn" not in html.lower()


def test_failed_rendering_returns_no_chart(monkeypatch):
    def broken(html, path, width=1000, height=600):
        raise RuntimeError("no browser")

    monkeypatch.setattr(chart, "render_png", broken)
    assert chart.chart_for_scan("XAUUSD", [Candle(1, 1, 1, 1, 1)], SETUP, "5m", 2) is None
    assert chart.chart_for_scan("XAUUSD", [], SETUP, "5m", 2) is None


def _browser_installed() -> bool:
    """Can Playwright start its (headless) Chromium here?"""
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _browser_installed(), reason="Playwright's Chromium isn't installed")
def test_real_chart_renders(tmp_path):
    from tests.markets_scenario import world

    path = chart.render_png(chart.build_html(world()["5m"], SETUP, "XAUUSD 5m · setup", 2), tmp_path / "c.png")
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) > 10_000


async def test_bot_sends_the_chart_then_the_card(tmp_path):
    from unittest.mock import AsyncMock, MagicMock

    from orchestrator.telegram_orchestrator import send_scan

    png = tmp_path / "c.png"
    png.write_bytes(b"\x89PNG fake")
    message = MagicMock()
    message.reply_photo, message.reply_text = AsyncMock(), AsyncMock()
    await send_scan(message, {**SETUP, "chart_path": str(png)}, "id1")
    message.reply_photo.assert_awaited_once()
    message.reply_text.assert_awaited()
