# Changelog

All notable changes. Versions follow [semantic versioning](https://semver.org).

## 1.1.0 (unreleased)

Chronos becomes an open-source assistant anyone can install: personal data out of the
code, agents as plug-ins, one gateway for every AI call, and code (not the AI) behind every number.

### Upgrading from 1.0

- Copy `config/profile.example.toml` to `config/profile.toml` and move your details there.
- Run `uv sync --all-extras`, or `uv sync` with every install group you use: groups you leave out are uninstalled.
- The database (`data/chronos.db`) is created and migrated automatically.
- The Forex agent is now the **Markets** agent: `FOREX_ACCOUNT_BALANCE` still works
  (`MARKETS_ACCOUNT_BALANCE` is preferred), and buttons on old cards keep working.
- The install group `forex` is now `markets`.

### Licence

- Chronos is now dual-licensed: **AGPL-3.0-only** (free; anyone who shares or hosts work built on it must publish it under the AGPL) or a **commercial licence** for closed-source use. See `NOTICE` and `COMMERCIAL.md`. Versions up to v1.0 were MIT, and copies of those keep their MIT rights.
- Copyright: Charles Were Angoye. The Chronos name and logo are not covered by the code licences.
- `THIRD_PARTY_NOTICES.md` credits the vendored chart library, the four models and the main packages, with their licences.
- Contributions are accepted under both licences (see `CONTRIBUTING.md`); sign off commits with `git commit -s`.

### Security and CI

- **Security fix: pillow 13.** pillow 11.3.0 had 96 published advisories (5 critical). moviepy 2.2.1, the latest, caps pillow below 12, so uv overrides the cap; reels and `/clip` were rendered and checked on pillow 13. The `/clip` matcher uses `get_flattened_data()`, since `getdata()` goes in pillow 14.
- **Security audit and type check in CI:** pip-audit over the exact locked versions, and pyright (basic) over all code, now at 0 errors. Fixing them turned up two real bugs: regenerating a draft of an unknown type crashed, and "is my entry good?" could crash when the code's plan had no stop. The Telegram handlers now fetch their message, button and user through small checked helpers.
- **Licence check in CI:** a new `Dependency licences` job installs every runtime extra and fails if any package's licence would clash with AGPL-3.0 plus a commercial licence (GPL, AGPL, non-commercial). Run it locally with `uv run python -m core.licences`.

### Setup page

- **Data page in Settings:** upload or remove the X and LinkedIn login cookies (checked, then saved to `data/secrets`; their contents are never shown), and clear the chat assistant's memory.
- **Chronos Settings** (`uv run python -m core.settings`; `core.setup` still works): the first time it's a step-by-step setup, after that it opens as Settings, with Save instead of steps.
- **Profile editor:** contact details, links, career, skills, experience, projects, education and chat personas, edited in the page instead of `config/profile.toml`. Each save is validated (an entry can't lose its company or degree), keeps the other sections, writes a `profile.toml.bak` backup, and makes the next CV pull GitHub and LinkedIn again at once.
- `uv run python -m core.setup` opens a local setup page: every key with where to get it and a Test button, and a switch per agent. Starting the bot before it's set up opens the page.
- A switched-off agent leaves the Telegram menu at once (the profile is re-read when it changes), and its commands answer that it is off.

### Platform

- **Chat memory in the database:** the assistant's recent conversation moves from `chat_memory.json` into `data/chronos.db` (table `chat_messages`, migration 7). The old file is imported once, then deleted; an unreadable one is left alone.
- **Plug-in agents:** each agent describes itself in `agents/<folder>/agent.toml`. The menu and the doctor read them; agents can be switched off in the profile.
- **`python -m core.doctor`:** checks the profile, keys, AI providers, each agent's install and keys, and the models, without printing secrets.
- **Local database** for drafts awaiting approval, runs, AI call logs, the trade journal and reminders. It survives restarts.
- **Lighter install:** `uv` with optional install groups; a multi-stage Docker image that runs as a non-root user.
- **Strict CI:** lint, tests, prompt-version lock, offline prompt test sets, lock-file check, secret scan, a Docker build, the licence check, the security audit and the type check, all required.

### AI

- **One gateway** (`core.llm`) for every call: Gemini by default; Groq, OpenRouter, OpenAI, Anthropic and local models supported; per-task order, fallbacks, timeouts, a daily budget per agent, and every call logged.
- **Structured outputs:** every JSON answer has a schema and is validated.
- **Prompts as versioned files** with a test set each; `--live` runs them on the real AI.
- **Chat and vision** use the gateway, with conversation turns and images and audio sent inline.

### Safety and privacy

- **Login sessions in `data/secrets/`:** the X and LinkedIn cookie files move out of the agent folders into `data/secrets/` (folder 700, files 600). Old files move there by themselves when the bot or Settings starts; loose permissions are tightened.
- Owner-only bot; owner data and private repositories out of prompts by default.
- Outside text (web pages, job listings, news, posts, email, calendar titles) is screened for prompt injection, by rules plus a small local model.
- Personal details in email (phone, card and account numbers, codes) are masked before any AI sees them.
- Templates escape their input; the Critic blocks a post when it can't review it.

### Agents

- **Markets** (was Forex): any symbol; swappable price data; code detects swings, breaks of structure, fair value gaps, order blocks and liquidity sweeps; your strategy as a settings file; entries, stop and targets computed by code, with the AI only explaining; split-entry risk check with at least 1:2 on the final target; news holds per currency; scans only in your session windows; a journal with replayed outcomes and a two-loss-a-day breaker; "is my entry good?".
- **Daily Briefing** (was Daily Updates, not built in 1.0): read-only inbox (IMAP) and calendar (secret iCal link), email sorted by the AI, approvals and markets, on `/briefing`; optional reminders before events.
- **Chat:** runs the other agents' read-only actions; voice notes transcribed locally; text in photos read locally.
- **Jobs:** contact details from the profile; job listings ranked by a small local model that beats the old keyword filter (F1 0.87 vs 0.77 on a labelled set); tailoring never adds skills the profile doesn't have.
- **Social:** Facebook and Instagram published and retried separately; replies to mentions on X become drafts for approval; one media library for the clip tool and the video agent; A/B scores feed the strategist.

### Removed

- Unused code: the content router, the old forex monitor, the legacy CLI and dead buttons.
- The AI choosing trade levels, and the generic AI "executive briefing" email.

## 1.0 (2026)

The first version, built for one person.
