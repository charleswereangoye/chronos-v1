"""Test-wide safety: tests never use real API keys or tokens.

`shared.config` loads `.env`, so without this a local test run could call
Gemini/Groq with the owner's keys, spend quota and depend on the network.
"""

import os

import pytest

_SECRET_PREFIXES = ("GEMINI_API_KEY", "GROQ_API_KEY", "META_", "X_PASSWORD", "TELEGRAM_BOT_TOKEN")


@pytest.fixture(autouse=True)
def _no_real_credentials(monkeypatch):
    for name in list(os.environ):
        if name.startswith(_SECRET_PREFIXES):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DRY_RUN", "true")
