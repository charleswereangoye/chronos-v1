"""Database, approval inbox, run records, and how the bot uses them."""

import sqlite3
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from core import db, drafts, markets, runs
from core import social as social_core
from shared.base_agent import AgentResult, AgentStatus


# --- database -----------------------------------------------------------------

def test_migrations_run_once_and_set_version():
    with db.connect() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"drafts", "runs"} <= tables
    with db.connect() as conn:  # second open: nothing re-applied
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)


def test_database_file_is_private():
    with db.connect():
        pass
    assert oct(db.db_path().stat().st_mode & 0o777) == "0o600"


def test_failed_write_rolls_back():
    with pytest.raises(sqlite3.IntegrityError):
        with db.connect() as conn:
            conn.execute("INSERT INTO runs (id, agent, action, trigger, status, started_at) VALUES ('a','x','y','test','ok','t')")
            conn.execute("INSERT INTO runs (id, agent, action, trigger, status, started_at) VALUES ('a','x','y','test','ok','t')")
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


# --- drafts -------------------------------------------------------------------

def test_draft_lifecycle():
    d = drafts.create("social", "persona", {"quote": "hi"})
    assert d.status == "pending" and len(d.id) == 8
    drafts.update_payload(d.id, {"quote": "edited"})
    assert drafts.get(d.id).payload == {"quote": "edited"}
    drafts.set_status(d.id, "published", via="telegram", result={"networks": {"x": True}})
    stored = drafts.get(d.id)
    assert stored.status == "published" and stored.decided_via == "telegram" and stored.result["networks"]["x"]
    assert drafts.get_open(d.id) is None


def test_expired_drafts_close_themselves():
    d = drafts.create("markets", "trade_idea", {"pair": "XAUUSD"}, ttl=timedelta(seconds=-1))
    assert drafts.get_open(d.id) is None
    assert drafts.get(d.id).status == "expired"
    assert drafts.list_open("markets") == []


def test_list_open_newest_first_and_filtered():
    a = drafts.create("social", "news", {})
    b = drafts.create("social", "persona", {})
    drafts.create("markets", "trade_idea", {})
    assert [d.id for d in drafts.list_open("social")] == [b.id, a.id]
    assert [d.id for d in drafts.list_open("social", "news")] == [a.id]


def test_drafts_survive_a_restart(monkeypatch):
    d = drafts.create("social", "persona", {"quote": "keep me"})
    monkeypatch.setattr(db, "_migrated", set())  # as if the process restarted
    assert drafts.get_open(d.id).payload["quote"] == "keep me"


# --- runs ---------------------------------------------------------------------

async def test_run_success_and_handled_failure():
    async with runs.record("markets", "scan", trigger="test", input={"pair": "XAUUSD"}) as run:
        run.output = {"trade_action": "NEUTRAL_STANDBY"}
    async with runs.record("markets", "scan", trigger="test") as run:
        run.fail("no candles")
    latest, first = runs.recent("markets")
    assert first["status"] == "succeeded" and first["output"] == {"trade_action": "NEUTRAL_STANDBY"}
    assert first["input"] == {"pair": "XAUUSD"} and first["duration_ms"] >= 0
    assert latest["status"] == "failed" and latest["error"] == "no candles"


async def test_run_that_raises_is_recorded_and_reraised():
    with pytest.raises(RuntimeError):
        async with runs.record("social", "publish", trigger="test"):
            raise RuntimeError("boom")
    assert runs.recent("social")[0]["error"] == "RuntimeError: boom"


# --- market trade ideas ----------------------------------------------------------

class FakeForex:
    def __init__(self, result):
        self.result = result

    async def run(self, payload):
        return self.result


async def test_scan_is_recorded_as_a_run(monkeypatch):
    monkeypatch.setattr(markets.agents, "markets", lambda: FakeForex(AgentResult(status=AgentStatus.SUCCESS, data={"trade_action": "READY_FOR_HITL_REVIEW"})))
    await markets.scan("XAUUSD", trigger="schedule")
    run = runs.recent("markets")[0]
    assert run["trigger"] == "schedule" and run["status"] == "succeeded"
    assert run["output"] == {"trade_action": "READY_FOR_HITL_REVIEW"}


async def test_failed_scan_is_recorded_as_failed(monkeypatch):
    monkeypatch.setattr(markets.agents, "markets", lambda: FakeForex(AgentResult(status=AgentStatus.FAILED, error_message="feed down")))
    await markets.scan("XAUUSD")
    assert runs.recent("markets")[0]["error"] == "feed down"


def test_trade_idea_approve_logs_once(monkeypatch):
    logged = []
    monkeypatch.setattr(markets, "record_approved_setup", lambda setup, idea_id=None: logged.append(setup))
    idea = markets.save_idea({"pair": "XAUUSD"})
    assert markets.approve_idea(idea) == {"pair": "XAUUSD"}
    assert markets.approve_idea(idea) is None  # a second tap does nothing
    assert logged == [{"pair": "XAUUSD"}]
    assert drafts.get(idea).status == "approved"


def test_dismissed_idea_cannot_be_approved():
    idea = markets.save_idea({"pair": "XAUUSD"})
    markets.dismiss_idea(idea)
    assert drafts.get(idea).status == "rejected"
    assert markets.approve_idea(idea) is None


async def test_approve_button_on_expired_idea_says_so(monkeypatch):
    from orchestrator import telegram_orchestrator as bot

    idea = drafts.create("markets", "trade_idea", {"pair": "XAUUSD"}, ttl=timedelta(seconds=-1)).id
    edited = AsyncMock()
    monkeypatch.setattr(bot, "safe_edit_message_text", edited)
    update = MagicMock()
    update.callback_query.answer = AsyncMock()
    update.callback_query.data = f"markets_approve_{idea}"
    await bot.handle_callback_query(update, MagicMock())
    assert "expired" in edited.call_args.args[1]


# --- social drafts --------------------------------------------------------------

def test_regenerate_replaces_the_old_draft():
    first = social_core.save({"type": "persona", "quote": "a"})
    second = social_core.save({"type": "persona", "quote": "b"}, replaces=first)
    assert drafts.get(first[social_core.DRAFT_ID]).status == "rejected"
    assert [d.id for d in social_core.pending()] == [second[social_core.DRAFT_ID]]


def test_replacing_a_published_draft_keeps_it_published():
    first = social_core.save({"type": "persona", "quote": "a"})
    social_core.record_publish(first, {"x_success": True, "meta_success": True})
    social_core.save({"type": "persona", "quote": "b"}, replaces=first)
    assert drafts.get(first[social_core.DRAFT_ID]).status == "published"


def test_edits_are_saved_without_the_internal_id():
    d = social_core.save({"type": "news", "news_text": "CPI"})
    d["news_text"] = "Core CPI m/m"
    social_core.update(d)
    assert drafts.get(d[social_core.DRAFT_ID]).payload == {"type": "news", "news_text": "Core CPI m/m"}


def test_partial_publish_then_retry_only_failed_network():
    d = social_core.save({"type": "persona", "quote": "a"})
    social_core.record_publish(d, {"x_success": True, "meta_success": False, "image_path": "/tmp/a.png", "meta_caption": "c"})
    failed = social_core.failed_upload()
    assert failed.status == "partially_published"
    assert failed.result["networks"] == {"x": True, "facebook": False, "instagram": False}
    social_core.record_retry(failed.id, {"x": True, "meta": True})
    assert drafts.get(failed.id).status == "published"
    assert social_core.failed_upload() is None


async def test_retry_menu_skips_networks_that_already_succeeded(monkeypatch):
    from orchestrator import telegram_orchestrator as bot

    d = social_core.save({"type": "persona", "quote": "a"})
    social_core.record_publish(d, {"x_success": True, "meta_success": False, "image_path": "/tmp/a.png", "meta_caption": "c"})
    publisher = MagicMock()
    publisher.post_to_x_stealth = AsyncMock(return_value=True)
    publisher.post_to_meta = MagicMock(return_value={"facebook": True, "instagram": True})
    monkeypatch.setattr(bot.agents, "social", lambda: MagicMock(publisher=publisher))
    update = MagicMock()
    update.message.text = "8. 🔁 Retry Failed Network Uploads"
    update.message.reply_text = AsyncMock()
    await bot.social_menu_handler(update, MagicMock())
    publisher.post_to_x_stealth.assert_not_called()
    publisher.post_to_meta.assert_called_once()
    assert drafts.get(d[social_core.DRAFT_ID]).status == "published"


async def test_drafts_command_reopens_the_newest_pending_draft():
    from orchestrator import telegram_orchestrator as bot

    social_core.save({"type": "news", "news_text": "old"})
    social_core.save({"type": "persona", "quote": "newest"})
    update = MagicMock()
    update.message.reply_text = AsyncMock()
    context = MagicMock()
    context.user_data = {}
    state = await bot.drafts_command(update, context)
    assert state == bot.REVIEW_POST
    assert context.user_data["draft"]["quote"] == "newest"
