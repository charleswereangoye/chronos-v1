# Writing your own agent

An agent is a folder under `agents/` with a manifest. Chronos finds it, shows it in
the Telegram menu and in `python -m core.doctor`, and checks its install group and
keys, without any change to the core. This guide builds a small **weather** agent
end to end.

## 1. The folder and its manifest

```
agents/weather/
├── __init__.py
├── agent.toml          the manifest (required)
├── forecast.py         the agent's logic
├── prompts/            one TOML file per LLM prompt (if it uses an LLM)
└── evals/              a test set per prompt
```

`agents/weather/agent.toml`:

```toml
name = "weather"                 # used in the profile's [agents] disabled list and in task names
title = "Weather Agent"
emoji = "🌦️"
order = 6                        # position in the main menu
status = "planned"               # "planned" shows the description; "ready" opens the agent
description = "Today's forecast for your city."
install_groups = []              # pyproject optional-dependency groups it needs, e.g. ["markets"]
python_modules = []              # modules to check for, e.g. ["numpy"]

[env]
required = []                    # .env keys it can't work without

[env.optional]
WEATHER_CITY = "your city, e.g. Nairobi"
```

That's enough for the agent to appear in the menu and the doctor. With `status = "planned"`, choosing it shows the description.

## 2. The logic

Keep the logic out of the Telegram layer. Put it in the agent folder, and add a
**use case** in `core/` that every client (menu, command, scheduler, chat) calls.

```python
# agents/weather/forecast.py
import httpx

def today(city: str) -> str:
    resp = httpx.get(f"https://wttr.in/{city}", params={"format": "3"}, timeout=10)  # always a timeout
    resp.raise_for_status()
    return resp.text.strip()
```

```python
# core/weather.py
import os

from core import runs


async def forecast(trigger: runs.Trigger = "telegram") -> str:
    """Never raises: a failure comes back as a message, and every call is recorded as a run."""
    import asyncio

    from agents.weather.forecast import today

    async with runs.record("weather", "forecast", trigger=trigger) as run:
        try:
            return await asyncio.to_thread(today, os.getenv("WEATHER_CITY", "Nairobi"))  # blocking work off the event loop
        except Exception as e:
            run.fail(str(e))
            return f"❌ No forecast: {e}"
```

Rules that apply to every agent (from [ENGINEERING_STANDARDS.md](ENGINEERING_STANDARDS.md)):

- **Timeouts on every network call.** Blocking work runs in `asyncio.to_thread`.
- **Fail closed.** No data means no answer. It never means invented data.
- **Outside text is untrusted:** pass it through `core.safety.screen(text, source=...)` before an LLM sees it, and `core.pii.scrub` if it may hold personal details.
- **Anything that leaves the machine** (a post, a message, an email) becomes a draft (`core.drafts.create`) and waits for approval.
- **Personal settings** go in the profile or `.env`, never in code.

## 3. Calling an LLM

Always use the gateway, so the user's providers, fallbacks, budgets and logs apply:

```python
from core.prompts import render
from shared.llm import generate_json_with_failover

answer = generate_json_with_failover(
    prompt_text=render("weather.summary", forecast=raw),  # prompt file, see below
    schema=WeatherSummary,                                # a Pydantic model: the answer must match it
)
```

The prompt lives in `agents/weather/prompts/summary.toml`:

```toml
version = 1
description = "Turns a raw forecast into one friendly line."
template = '''
Write one short, friendly line about today's weather from this forecast:
{{ forecast }}
Return a JSON object: {"line": "..."}
'''
```

Then lock its version (CI fails if a prompt changes without a new version):

```bash
uv run python -m core.prompts lock
```

Add a test set in `agents/weather/evals/summary.toml`: a few saved inputs, checks on the answer, a good sample answer that must pass and a bad one that must fail (see `core/evals.py` for the check types). `uv run python -m core.evals` runs them offline; `--live` runs them on the real AI.

**Never let an LLM produce a number the user acts on** (a price, a level, a score). Code computes it, and the LLM explains it.

## 4. Telegram

Open it from the main menu by adding an entry in `orchestrator/telegram_orchestrator.py`:

```python
async def _enter_weather(update, context):
    from core import weather

    await safe_reply(update.message, await weather.forecast())
    return MAIN_MENU

AGENT_ENTRIES = {
    ...,
    "weather": _enter_weather,
}
```

Then set `status = "ready"` in the manifest. For a command, register a `CommandHandler("weather", ...)` next to the others.

## 5. Tests

Add `tests/test_weather.py`. Tests never touch a real account or API: replace the network call (`monkeypatch`), and use the fixtures in `tests/conftest.py`, which strip secrets from the environment and give each test its own database.

```python
async def test_forecast(monkeypatch):
    from agents.weather import forecast as f
    from core import weather

    monkeypatch.setattr(f, "today", lambda city: "Nairobi: ⛅ +22°C")
    assert await weather.forecast(trigger="test") == "Nairobi: ⛅ +22°C"
```

```bash
uv run ruff check . && uv run pytest -q
```

## 6. Switching it off

A user who doesn't want it lists it in `config/profile.toml`:

```toml
[agents]
disabled = ["weather"]
```

Deleting the folder removes it completely.
