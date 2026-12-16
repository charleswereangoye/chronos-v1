"""Chart images of what the code saw, drawn with TradingView's Lightweight Charts.

The chart is drawn from the same candles the strategy engine used, so the picture
and the levels always agree: candles on the entry timeframe, markers at the sweep
and the change of character, and lines for both entries, the stop, both targets,
the fair value gap and the order block. Rendering uses the headless Chromium that
the jobs and social agents already install (Playwright); without it, or if
rendering fails, scans simply come without a picture.

The library is vendored (vendor/lightweight-charts.standalone.production.js), so
drawing a chart makes no network request.
"""

from __future__ import annotations

import json
import logging
import time
from functools import cache
from pathlib import Path
from typing import Any

from agents.markets_agent.market_data import Candle

logger = logging.getLogger("MarketChart")

VENDOR = Path(__file__).parent / "vendor" / "lightweight-charts.standalone.production.js"
CANDLES_SHOWN = 150
KEEP_FILES = 40

COLORS = {
    "entry": "#2962FF", "stop": "#F23645", "target": "#089981",
    "gap": "#9C27B0", "block": "#FF9800", "up": "#089981", "down": "#F23645",
}


@cache
def _library() -> str:
    return VENDOR.read_text(encoding="utf-8")


def lines_for(setup: dict[str, Any]) -> list[dict[str, Any]]:
    """Horizontal lines for a scan result's plan and evidence (empty without a setup)."""
    levels = setup.get("key_levels") or {}
    ev = setup.get("evidence") or {}
    out = []

    def add(price, title, color, style=0, width=2):
        if price is not None:
            out.append({"price": float(price), "title": title, "color": color, "lineStyle": style, "lineWidth": width})

    add(levels.get("entry_1_aggressive_fvg"), "Entry 1", COLORS["entry"])
    add(levels.get("entry_2_extreme_ob"), "Entry 2", COLORS["entry"], style=2)
    add(levels.get("stop_loss"), "Stop", COLORS["stop"])
    add(levels.get("target_1"), "Target 1", COLORS["target"])
    add(levels.get("target_2"), "Target 2", COLORS["target"], style=2)
    if ev.get("gap"):
        add(ev["gap"]["top"], "FVG", COLORS["gap"], style=1, width=1)
        add(ev["gap"]["bottom"], "", COLORS["gap"], style=1, width=1)
    if ev.get("block"):
        add(ev["block"]["top"], "OB", COLORS["block"], style=1, width=1)
        add(ev["block"]["bottom"], "", COLORS["block"], style=1, width=1)
    return out


def markers_for(setup: dict[str, Any], first_ts: int) -> list[dict[str, Any]]:
    ev = setup.get("evidence") or {}
    bull = str(setup.get("market_bias", "")).upper() == "BULLISH"
    out = []
    if ev.get("sweep") and ev["sweep"]["time"] >= first_ts:
        out.append({"time": ev["sweep"]["time"], "position": "belowBar" if bull else "aboveBar",
                    "color": COLORS["block"], "shape": "arrowUp" if bull else "arrowDown", "text": "Sweep"})
    if ev.get("choch") and ev["choch"]["time"] >= first_ts:
        out.append({"time": ev["choch"]["time"], "position": "aboveBar" if bull else "belowBar",
                    "color": COLORS["entry"], "shape": "circle", "text": "CHOCH"})
    return sorted(out, key=lambda m: m["time"])


def build_html(candles: list[Candle], setup: dict[str, Any], title: str, decimals: int = 2,
               width: int = 1000, height: int = 560) -> str:
    """A self-contained page that draws the chart and sets window.chartReady."""
    shown = candles[-CANDLES_SHOWN:]
    data = [{"time": c.timestamp, "open": c.open, "high": c.high, "low": c.low, "close": c.close} for c in shown]
    payload = {
        "candles": data,
        "lines": lines_for(setup),
        "markers": markers_for(setup, shown[0].timestamp) if shown else [],
        "title": title,
        "precision": decimals,
        "colors": COLORS,
        "width": width,
        "height": height,
    }
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
html,body{{margin:0;background:#131722;font-family:Arial,sans-serif}}
#title{{color:#D1D4DC;font-size:16px;padding:8px 12px}}
</style></head><body>
<div id="title"></div><div id="chart"></div>
<script>{_library()}</script>
<script>
const P = {json.dumps(payload)};
document.getElementById('title').textContent = P.title;
const chart = LightweightCharts.createChart(document.getElementById('chart'), {{
  width: P.width, height: P.height,
  layout: {{ background: {{ color: '#131722' }}, textColor: '#D1D4DC' }},
  grid: {{ vertLines: {{ color: '#1E222D' }}, horzLines: {{ color: '#1E222D' }} }},
  timeScale: {{ timeVisible: true, secondsVisible: false }},
  rightPriceScale: {{ borderColor: '#2A2E39' }},
}});
const series = chart.addCandlestickSeries({{
  upColor: P.colors.up, downColor: P.colors.down, borderVisible: false,
  wickUpColor: P.colors.up, wickDownColor: P.colors.down,
  priceFormat: {{ type: 'price', precision: P.precision, minMove: Math.pow(10, -P.precision) }},
}});
series.setData(P.candles);
for (const l of P.lines) series.createPriceLine({{ price: l.price, color: l.color, lineWidth: l.lineWidth, lineStyle: l.lineStyle, axisLabelVisible: true, title: l.title }});
if (P.markers.length) series.setMarkers(P.markers);
chart.timeScale().fitContent();
requestAnimationFrame(() => requestAnimationFrame(() => {{ window.chartReady = true; }}));
</script></body></html>"""


def render_png(html: str, path: Path, width: int = 1000, height: int = 600) -> Path:
    """Draw the page in headless Chromium and save a screenshot. Raises if Playwright isn't there."""
    from playwright.sync_api import sync_playwright

    path.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": width, "height": height})
            page.route("**/*", lambda route: route.abort() if not route.request.url.startswith(("about:", "data:")) else route.continue_())
            page.set_content(html)
            page.wait_for_function("window.chartReady === true", timeout=10_000)
            page.screenshot(path=str(path), full_page=True)
        finally:
            browser.close()
    return path


def chart_for_scan(symbol: str, candles: list[Candle], setup: dict[str, Any], timeframe: str, decimals: int) -> str | None:
    """A PNG of the scan (path), or None if it can't be drawn. Never raises."""
    if not candles:
        return None
    from core.db import data_dir

    folder = data_dir() / "charts"
    bias = str(setup.get("market_bias", "")).lower()
    title = f"{symbol} {timeframe} · {bias or 'no'} bias" + (" · setup" if (setup.get("key_levels") or {}).get("entry_1_aggressive_fvg") is not None else "")
    path = folder / f"{symbol}_{int(time.time())}.png"
    try:
        render_png(build_html(candles, setup, title, decimals), path)
    except Exception as e:  # no Playwright, no browser, or a drawing error: the scan still works
        logger.info("No chart for %s: %s", symbol, type(e).__name__)
        return None
    for old in sorted(folder.glob("*.png"), key=lambda f: f.stat().st_mtime)[:-KEEP_FILES]:  # keep the folder small
        old.unlink(missing_ok=True)
    return str(path)
