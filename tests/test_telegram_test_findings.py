"""Regressions for what the first end-to-end Telegram test found (2026-12-17)."""

from datetime import UTC, datetime, timedelta

import pytest

from agents.markets_agent import calendar_monitor
from agents.markets_agent.calendar_monitor import CalendarMonitor, CalendarUnavailable
from core import markets
from orchestrator.telegram_orchestrator import format_markdown_to_telegram_html, format_markets_card


class Resp:
    def __init__(self, status, payload=None):
        self.status_code, self.payload = status, payload or []

    def json(self):
        return self.payload


@pytest.fixture(autouse=True)
def empty_calendar_cache():
    CalendarMonitor._cache.clear()
    yield
    CalendarMonitor._cache.clear()


# --- 1. a failing news calendar is "unavailable", never "clear" --------------------------------

def test_rate_limited_feed_is_reported_not_treated_as_no_news(monkeypatch):
    monkeypatch.setattr(calendar_monitor.requests, "get", lambda *a, **k: Resp(429))
    with pytest.raises(CalendarUnavailable, match="429"):
        CalendarMonitor().fetch_economic_calendar()


async def test_shield_says_unavailable(monkeypatch):
    monkeypatch.setattr(calendar_monitor.requests, "get", lambda *a, **k: Resp(429))
    monkeypatch.setattr(markets.agents, "calendar", CalendarMonitor)
    report = await markets.calendar_shield("XAUUSD")
    assert not report.ok and "429" in report.error and "rate limited" in report.error


def test_one_download_an_hour_and_the_last_copy_on_failure(monkeypatch):
    soon = (datetime.now(UTC) + timedelta(hours=3)).isoformat()
    calls = []

    def get(*a, **k):
        calls.append(1)
        return Resp(200, [{"title": "CPI m/m", "country": "USD", "impact": "High", "date": soon}])

    monkeypatch.setattr(calendar_monitor.requests, "get", get)
    cal = CalendarMonitor()
    for _ in range(12):  # an hour of 5-minute scans
        assert [e.title for e in cal.fetch_economic_calendar()] == ["CPI m/m"]
    assert len(calls) == 1

    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    CalendarMonitor._cache.clear()
    cal.fetch_economic_calendar()
    clock[0] = 2 * 3600  # an hour later the feed refuses: the earlier copy is used
    monkeypatch.setattr(calendar_monitor.requests, "get", lambda *a, **k: Resp(429))
    assert [e.title for e in cal.fetch_economic_calendar()] == ["CPI m/m"]
    clock[0] = 4 * 24 * 3600  # days later the copy is too old to trust
    with pytest.raises(CalendarUnavailable):
        cal.fetch_economic_calendar()


def test_card_warns_when_news_is_unknown():
    card, _ = format_markets_card({"pair": "XAUUSD", "calendar_ok": False, "calendar_error": "HTTP 429 (rate limited)",
                                   "no_setup_reason": "waiting"}, "id")
    assert "News calendar unavailable" in card and "check upcoming high-impact news yourself" in card


# --- 2. nothing to approve without a setup ------------------------------------------------------

def test_no_approve_button_without_a_setup():
    _, markup = format_markets_card({"pair": "XAUUSD", "trade_action": "NEUTRAL_STANDBY", "no_setup_reason": "waiting"}, "id")
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert not any("Approve" in t for t in labels) and any("Refresh" in t for t in labels)
    _, markup = format_markets_card({"pair": "XAUUSD", "key_levels": {"entry_1_aggressive_fvg": 1.0}}, "id")
    assert any("Approve" in b.text for row in markup.inline_keyboard for b in row)


# --- 3. evidence prices are rounded -----------------------------------------------------------------

def test_evidence_is_rounded_to_the_symbols_decimals():
    from agents.markets_agent import strategy as st
    from tests.markets_scenario import INST, world

    rough = {tf: [type(c)(c.timestamp, c.open + 0.0000123, c.high + 0.0000123, c.low + 0.0000123, c.close + 0.0000123)
                  for c in bars] for tf, bars in world().items()}
    setup = st.evaluate(INST, rough)
    assert isinstance(setup, st.Setup)
    ev = setup.evidence
    values = [ev["choch"]["level"], ev["sweep"]["level"], ev["extreme"], ev["price"], ev["gap"]["top"], ev["block"]["bottom"], ev["zone"]["top"]]
    assert all(v == round(v, INST.decimals) for v in values)


# --- 4. underscores survive in Telegram --------------------------------------------------------------

@pytest.mark.parametrize("markdown, html", [
    ("*Status:* `READY_FOR_HITL_REVIEW`", "<b>Status:</b> <code>READY_FOR_HITL_REVIEW</code>"),
    ("_Use the menu or /check_market._", "<i>Use the menu or /check_market.</i>"),
    ("snake_case_name stays", "snake_case_name stays"),
    ("real _italics_ work", "real <i>italics</i> work"),
    ("`a*b*c` and *bold*", "<code>a*b*c</code> and <b>bold</b>"),
    ("x < y & z", "x &lt; y &amp; z"),
])
def test_markdown_to_html(markdown, html):
    assert format_markdown_to_telegram_html(markdown) == html


# --- 5. the job radar de-duplicates and says how it ranked ------------------------------------------

async def test_radar_dedupes_and_explains_without_the_model(monkeypatch):
    from agents.job_seeking import job_scraper, relevance
    from agents.job_seeking.job_scraper import JobScraper

    monkeypatch.setattr(relevance, "embedder", lambda: None)
    from agents.job_seeking import sources as extra_sources

    monkeypatch.setattr(extra_sources, "extra_sources", lambda candidate: [])  # no network in tests

    class Synth:
        async def get_base_profile(self, force_refresh=False):
            return {"seniority_level": "junior", "skills": ["Python"]}

    scraper = JobScraper.__new__(JobScraper)
    scraper.synthesizer = Synth()
    job = {"source": "R", "title": "Junior Python Developer", "company": "Acme", "url": "u", "tags": [], "description": "Python"}
    for name in ("fetch_remotive_jobs", "fetch_arbeitnow_jobs", "fetch_remoteok_jobs", "fetch_jobicy_jobs"):
        setattr(scraper, name, lambda seniority_level="junior", filter_jobs=True: [dict(job)])
    prompts = []
    monkeypatch.setattr(job_scraper, "generate_content_with_failover",
                        lambda prompt_text: prompts.append(str(prompt_text)) or type("C", (), {"text": "matches"})())
    reply = await scraper.find_matches()
    assert prompts[0].count("Junior Python Developer") == 1  # four boards, one listing
    assert "Filtered by keywords" in reply
