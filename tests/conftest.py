"""Test-wide safety: tests never use real API keys or tokens.

`shared.config` loads `.env`, so without this a local test run could call
Gemini/Groq with the owner's keys, spend quota and depend on the network.
"""

import os

import pytest

_SECRET_PREFIXES = (
    "GEMINI_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY",
    "META_", "X_PASSWORD", "TELEGRAM_BOT_TOKEN", "GITHUB_PAT", "GITHUB_TOKEN", "LINKEDIN_PASSWORD",
    "IMAP_", "CALENDAR_ICS_URL", "SMTP_", "BRIEFING_TIMEZONE", "REMINDER_", "VOICE_NOTES", "TWELVEDATA_API_KEY", "JOOBLE_API_KEY",
)


@pytest.fixture(autouse=True)
def _no_real_credentials(monkeypatch):
    for name in list(os.environ):
        if name.startswith(_SECRET_PREFIXES):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DRY_RUN", "true")


@pytest.fixture(autouse=True)
def _example_profile(monkeypatch):
    """Tests always run against the example profile, never the owner's real one."""
    from core import profile

    monkeypatch.setenv("CHRONOS_PROFILE", str(profile.EXAMPLE_PATH))
    profile.load_profile.cache_clear()
    yield
    profile.load_profile.cache_clear()


@pytest.fixture(autouse=True)
def _temp_database(monkeypatch, tmp_path):
    """Each test gets its own empty database file, never data/chronos.db."""
    monkeypatch.setenv("CHRONOS_DATA_DIR", str(tmp_path / "data"))
    # ...and never imports (then deletes) the owner's real chat_memory.json into it
    from core import chat_memory

    monkeypatch.setattr(chat_memory, "LEGACY_FILE", tmp_path / "no_legacy_chat_memory.json")


@pytest.fixture(autouse=True)
def _fresh_safety_classifier():
    """The injection classifier is cached per process; each test decides for itself."""
    from core import safety

    safety._classifier.cache_clear()
    yield
    getattr(safety._classifier, "cache_clear", lambda: None)()  # a test may have replaced it


@pytest.fixture(autouse=True)
def _default_llm_config(monkeypatch, tmp_path):
    """Tests use config/llm.toml only, never the owner's config/llm.local.toml."""
    from core.llm import config as llm_config

    monkeypatch.setenv("CHRONOS_LLM_CONFIG", str(tmp_path / "no-local-llm.toml"))
    llm_config.load.cache_clear()
    yield
    llm_config.load.cache_clear()


@pytest.fixture(autouse=True)
def _default_markets_config(monkeypatch, tmp_path):
    """Tests use config/markets.toml only, never the owner's config/markets.local.toml."""
    from agents.markets_agent import instruments

    monkeypatch.setenv("CHRONOS_MARKETS_CONFIG", str(tmp_path / "no-local-markets.toml"))
    instruments.config.cache_clear()
    yield
    instruments.config.cache_clear()


@pytest.fixture(autouse=True)
def _example_strategy(monkeypatch):
    """Tests use the shipped example strategy, never the owner's config/strategy.toml."""
    from agents.markets_agent import strategy

    monkeypatch.setenv("CHRONOS_STRATEGY", str(strategy.EXAMPLE_PATH))
    strategy.load_strategy.cache_clear()
    yield
    strategy.load_strategy.cache_clear()


@pytest.fixture(autouse=True)
def _no_chart_rendering(monkeypatch):
    """Scans in tests don't launch a browser to draw charts; the chart tests switch it on."""
    monkeypatch.setenv("MARKET_CHARTS", "off")
