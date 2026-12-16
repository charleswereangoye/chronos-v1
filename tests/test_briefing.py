"""The Daily Briefing (step E2): every part assembled by code; the LLM only sorts email."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from agents.daily_updates import briefing, calendar_feed, inbox
from agents.daily_updates.calendar_feed import CalendarEvent
from agents.daily_updates.inbox import Email
from core import drafts
from core import markets as markets_core

NAIROBI = ZoneInfo("Africa/Nairobi")
NOW = datetime(2026, 12, 17, 6, 30, tzinfo=NAIROBI)  # a Thursday


def mail(sender_email, subject, snippet, sender="", unread=True):
    return Email("1", sender or sender_email, sender_email, subject, NOW, snippet, unread, False)


RECRUITER = mail("priya@acme.example.com", "Quick call this week?", "Could you share two times for a call?", "Priya")
BANK = mail("alerts@bank.example.com", "Card payment due tomorrow", "Your balance is due on 18 December.", "Example Bank")
NEWS = mail("news@digest.example.com", "10 tools", "This week in tech... Unsubscribe", "Weekly Digest")


# --- sorting ---------------------------------------------------------------------------------

def test_rules_sort_without_an_llm():
    assert [briefing.sort_by_rules(m).category for m in (RECRUITER, BANK, NEWS)] == ["reply", "important", "noise"]
    alert = mail("no-reply@accounts.example.com", "Security alert", "New sign-in detected")
    assert briefing.sort_by_rules(alert).category == "important"  # automated, but it matters


def test_llm_sorts_and_the_rules_fill_gaps(monkeypatch):
    seen = {}

    def fake_llm(prompt_text, **kw):
        seen["prompt"] = str(prompt_text)
        return {"emails": [{"id": "m1", "category": "reply", "why": "asks for call times"}, {"id": "m9", "category": "reply", "why": "invented"}]}

    monkeypatch.setattr(briefing, "generate_json_with_failover", fake_llm)
    out, by = briefing.sort_emails([RECRUITER, NEWS], "Alex")
    assert by == "llm" and [(s.category, s.why) for s in out] == [("reply", "asks for call times"), ("noise", "automated or bulk mail")]
    assert "priya@acme.example.com" in seen["prompt"] and "Alex" in seen["prompt"]


def test_llm_failure_falls_back_to_rules(monkeypatch):
    def down(*a, **k):
        raise RuntimeError("all providers failed")

    monkeypatch.setattr(briefing, "generate_json_with_failover", down)
    out, by = briefing.sort_emails([RECRUITER, BANK], "Alex")
    assert by == "code" and [s.category for s in out] == ["reply", "important"]


# --- the whole briefing -----------------------------------------------------------------------

@pytest.fixture
def parts(monkeypatch):
    monkeypatch.setenv("BRIEFING_TIMEZONE", "Africa/Nairobi")
    events = [
        CalendarEvent("Standup", datetime(2026, 12, 17, 9, 0, tzinfo=NAIROBI), datetime(2026, 12, 17, 9, 15, tzinfo=NAIROBI), False),
        CalendarEvent("Office closed", datetime(2026, 12, 17, 0, 0, tzinfo=NAIROBI), datetime(2026, 12, 18, 0, 0, tzinfo=NAIROBI), True),
    ]
    monkeypatch.setattr(calendar_feed, "today", lambda now=None, ics=None: events)
    monkeypatch.setattr(inbox, "fetch_recent", lambda hours=24, limit=20, settings=None: [RECRUITER, BANK, NEWS])
    monkeypatch.setattr(briefing, "generate_json_with_failover", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no llm")))

    async def shield(pair="XAUUSD", max_events=5):
        return markets_core.ShieldReport(ok=True, events=[
            markets_core.CalendarEvent(time_utc="2026-12-17T13:30:00+00:00", country="USD", title="CPI m/m"),
            markets_core.CalendarEvent(time_utc="2026-12-18T13:30:00+00:00", country="USD", title="Tomorrow's thing"),
        ])

    monkeypatch.setattr(markets_core, "calendar_shield", shield)
    drafts.create("social", "post", {"q": 1})
    drafts.create("markets", "trade_idea", {"pair": "XAUUSD"})


async def test_full_briefing(parts):
    b = await briefing.build(now=NOW, owner="Alex")
    text = briefing.format_briefing(b)
    assert "DAILY BRIEFING*: Thursday 17 December" in text
    assert "`all day` Office closed" in text and "`09:00–09:15` Standup" in text
    assert "*Needs a reply:*" in text and "Priya, _Quick call this week?_" in text
    assert "*Important:*" in text and "Example Bank" in text
    assert "1 newsletters, promotions or notifications left out" in text and "Weekly Digest" not in text
    assert "Sorted by simple rules" in text
    assert "1 social posts to review" in text and "1 trade ideas to approve or dismiss" in text
    assert "10:00–13:00, 15:30–18:30" in text  # the UTC scan windows in Nairobi time
    assert "16:30 USD CPI m/m" in text and "Tomorrow's thing" not in text
    assert "never sends email" in text


async def test_each_part_fails_on_its_own(parts, monkeypatch):
    def no_calendar(now=None, ics=None):
        raise calendar_feed.CalendarError("The calendar isn't set up: add CALENDAR_ICS_URL")

    def no_inbox(hours=24, limit=20, settings=None):
        raise inbox.InboxError("Email isn't set up: add IMAP_USER and IMAP_PASSWORD")

    monkeypatch.setattr(calendar_feed, "today", no_calendar)
    monkeypatch.setattr(inbox, "fetch_recent", no_inbox)
    text = briefing.format_briefing(await briefing.build(now=NOW, owner="Alex"))
    assert "CALENDAR ICS URL" in text and "IMAP USER and IMAP PASSWORD" in text  # underscores are cleaned for Markdown
    assert "1 social posts to review" in text and "CPI m/m" in text  # the rest still shows


async def test_weekend_has_no_scans(parts):
    saturday = datetime(2026, 12, 19, 7, 0, tzinfo=NAIROBI)
    text = briefing.format_briefing(await briefing.build(now=saturday, owner="Alex"))
    assert "No scheduled scans today" in text


async def test_core_records_a_run(parts):
    from core import briefing as briefing_core
    from core import runs

    text = await briefing_core.daily(trigger="test")
    assert "DAILY BRIEFING" in text
    run = runs.recent("daily_updates")[0]
    assert run["status"] == "succeeded" and run["output"]["emails"] == 3
