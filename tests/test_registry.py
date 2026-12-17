"""Agent registry, profile on/off switches, Telegram main menu and the doctor."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from core import doctor, registry
from core import profile as profile_mod
from orchestrator import telegram_orchestrator as bot


@pytest.fixture
def profile_with(monkeypatch, tmp_path):
    """Write a profile with the given [agents] disabled list and load it."""

    def make(disabled):
        f = tmp_path / "p.toml"
        f.write_text(f'[owner]\nname = "Sam"\n[agents]\ndisabled = {disabled!r}\n'.replace("'", '"'))
        monkeypatch.setenv("CHRONOS_PROFILE", str(f))
        profile_mod.load_profile.cache_clear()

    return make


def test_all_five_agents_have_manifests_in_menu_order():
    assert [m.name for m in registry.all_agents()] == ["social", "jobs", "markets", "daily_updates", "chat"]


def test_manifest_names_are_unique_and_folders_known():
    manifests = registry.all_agents()
    assert len({m.name for m in manifests}) == len(manifests)
    assert registry.get("markets").folder == "markets_agent"


def test_menu_matches_v1_layout_when_all_enabled():
    assert bot.main_menu_keyboard() == [
        ["1. 🌐 Social Agent"],
        ["2. 💼 Job Seeking Agent"],
        ["3. 📈 Markets Agent"],
        ["4. ☀️ Daily Briefing Agent"],
        ["5. 🤖 General AI Chatbot"],
        ["0. ❌ Exit"],
    ]


def test_disabled_agents_leave_the_menu_and_numbers_close_up(profile_with):
    profile_with(["social", "daily_updates"])
    assert bot.main_menu_keyboard() == [
        ["1. 💼 Job Seeking Agent"],
        ["2. 📈 Markets Agent"],
        ["3. 🤖 General AI Chatbot"],
        ["0. ❌ Exit"],
    ]
    assert bot.agent_for_choice("2. 📈 Markets Agent").name == "markets"


@pytest.mark.parametrize(("text", "expected"), [("3. 📈 Markets Agent", "markets"), ("5", "chat"), ("0. Exit", None), ("9", None), ("hello", None)])
def test_agent_for_choice(text, expected):
    agent = bot.agent_for_choice(text)
    assert (agent.name if agent else None) == expected


def _update(text):
    update = MagicMock()
    update.message.text = text
    update.message.reply_text = AsyncMock()
    return update


async def test_choosing_markets_opens_its_menu():
    state = await bot.main_menu_handler(_update("3. 📈 Markets Agent"), MagicMock())
    assert state == bot.MARKETS_MENU


async def test_planned_agent_explains_itself_and_stays_on_main_menu(monkeypatch, tmp_path):
    import shutil

    for folder in registry.AGENTS_DIR.iterdir():  # the real agents, plus one that isn't built yet
        if (folder / "agent.toml").is_file():
            shutil.copytree(folder, tmp_path / folder.name, ignore=shutil.ignore_patterns("__pycache__"))
    (tmp_path / "weather").mkdir()
    (tmp_path / "weather" / "agent.toml").write_text('name = "weather"\ntitle = "Weather"\norder = 9\nstatus = "planned"\n')
    monkeypatch.setattr(registry, "AGENTS_DIR", tmp_path)
    registry.all_agents.cache_clear()
    try:
        update = _update("6")
        state = await bot.main_menu_handler(update, MagicMock())
        assert state == bot.MAIN_MENU
        assert "still in production" in update.message.reply_text.call_args.args[0]
    finally:
        registry.all_agents.cache_clear()


async def test_choosing_the_briefing_runs_it(monkeypatch):
    from core import briefing as briefing_core

    async def fake_daily(trigger="telegram"):
        return "☀️ DAILY BRIEFING test"

    monkeypatch.setattr(briefing_core, "daily", fake_daily)
    update = _update("4. ☀️ Daily Briefing Agent")
    assert await bot.main_menu_handler(update, MagicMock()) == bot.MAIN_MENU
    assert any("DAILY BRIEFING test" in str(c.args[0]) for c in update.message.reply_text.call_args_list)


async def test_agent_with_missing_install_says_how_to_install(monkeypatch):
    monkeypatch.setattr(registry, "_module_installed", lambda m: m != "numpy")
    update = _update("3")
    state = await bot.main_menu_handler(update, MagicMock())
    assert state == bot.MAIN_MENU
    assert "uv sync --extra markets" in update.message.reply_text.call_args.args[0]


def test_new_plugin_folder_is_discovered(monkeypatch, tmp_path):
    (tmp_path / "weather").mkdir()
    (tmp_path / "weather" / "agent.toml").write_text('name = "weather"\ntitle = "Weather"\norder = 9\n')
    monkeypatch.setattr(registry, "AGENTS_DIR", tmp_path)
    registry.all_agents.cache_clear()
    try:
        assert [m.name for m in registry.all_agents()] == ["weather"]
    finally:
        registry.all_agents.cache_clear()


def test_doctor_fails_without_bot_keys(monkeypatch):
    for key in ("TELEGRAM_BOT_TOKEN", "OWNER_TELEGRAM_ID"):
        monkeypatch.delenv(key, raising=False)
    lines, can_start = doctor.report()
    assert not can_start
    assert any("TELEGRAM_BOT_TOKEN is not set" in line for line in lines)


def test_doctor_passes_with_keys_and_never_prints_them(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "secret-token-value")
    monkeypatch.setenv("OWNER_TELEGRAM_ID", "12345")
    monkeypatch.setenv("GEMINI_API_KEY_1", "secret-gemini-value")
    lines, can_start = doctor.report()
    text = "\n".join(lines)
    assert can_start
    assert "secret-token-value" not in text and "secret-gemini-value" not in text


def test_doctor_flags_unknown_disabled_names(profile_with):
    profile_with(["sociall"])
    lines, _ = doctor.report()
    assert any("'sociall'" in line for line in lines)


def test_doctor_and_startup_log_configured_optional_keys_without_values(monkeypatch, caplog):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "secret-token-value")
    monkeypatch.setenv("OWNER_TELEGRAM_ID", "12345")
    monkeypatch.setenv("GEMINI_API_KEY_1", "secret-gemini-value")
    monkeypatch.setenv("TWELVEDATA_API_KEY", "secret-twelvedata-value")
    monkeypatch.setenv("JOOBLE_API_KEY", "secret-jooble-value")
    monkeypatch.setenv("IMAP_USER", "me@example.com")

    lines, can_start = doctor.report()
    text = "\n".join(lines)
    assert can_start
    assert "configured: TWELVEDATA_API_KEY" in text
    assert "JOOBLE_API_KEY" in text
    assert "IMAP_USER" in text
    assert "secret-twelvedata-value" not in text and "secret-jooble-value" not in text

    with caplog.at_level("INFO"):
        bot._log_startup_environment()
    assert "TWELVEDATA_API_KEY" in caplog.text
    assert "JOOBLE_API_KEY" in caplog.text
    assert "secret-twelvedata-value" not in caplog.text and "secret-jooble-value" not in caplog.text
