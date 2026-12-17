<div align="center">

<img src="assets/banner.jpg" alt="Chronos Banner" width="100%"/>

<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/wordmark-dark.png">
    <img src="assets/brand/wordmark-light.png" alt="Chronos" height="64">
  </picture>
</h1>

**A personal multi-agent assistant you run yourself and control from Telegram.**

Five agents cover a working day: social media, job hunting, markets, a daily briefing, and a general chat assistant. Anything that would post, send or publish waits for your approval first.

[![CI](https://github.com/charleswereangoye/chronos-v1/actions/workflows/ci.yml/badge.svg)](https://github.com/charleswereangoye/chronos-v1/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.12+-blue.svg)
![License](https://img.shields.io/badge/License-AGPL--3.0%20or%20commercial-D4A64A.svg)

</div>

The five agents mirror the author's own routine (a developer who trades and runs a trading-humour page). Keep the ones you need, switch the rest off in Chronos Settings, or add your own: each agent is a plug-in folder.

---

## The agents

| Agent | What it does | Install group | Needs |
|---|---|---|---|
| 🌐 **Social** | Researches, writes and critiques posts (memes, news, insights), renders images and reels, and publishes to Facebook, Instagram and X **after you approve**. Drafts replies to mentions on X for approval. A media toolkit (`/clip`) downloads and trims videos for memes. | `social`, `media` | Meta Graph API token; X optional (see [platform rules](#platform-rules)) |
| 💼 **Jobs** | Builds your profile from `config/profile.toml` (plus GitHub and LinkedIn if you turn them on), finds jobs on Remotive, Arbeitnow, RemoteOK, Jobicy, Himalayas, We Work Remotely and Jooble, plus your **LinkedIn, Indeed and Glassdoor job alert emails**, ranks them with a small local model, and writes tailored CV and cover-letter PDFs and interview prep. | `jobs` | nothing extra; `JOOBLE_API_KEY`, email settings and `GITHUB_PAT` optional |
| 📈 **Markets** | A consultant for forex, gold, indices and crypto: finds your strategy's setups **with code** (swings, breaks of structure, fair value gaps, order blocks, liquidity sweeps), sizes them to 1% risk, holds off around high-impact news, answers "is my entry good?", keeps a journal, and sends a **chart of what it saw** with every scan. **It never places trades.** | `markets` | `TWELVEDATA_API_KEY` (free) for spot prices; without it, Yahoo (gold there is futures) |
| ☀️ **Daily Briefing** | Today's calendar, email that needs you, what's waiting for approval, and the markets, on `/briefing`. Optional reminders before events. **Read-only**: it never sends email or changes your calendar. | `briefing` | an IMAP app password and/or a secret iCal link |
| 🤖 **Chat** | A general assistant for text, voice notes and photos. It can also run the other agents' read-only actions ("how does gold look?", "brief me", "any new jobs?"). | (core) | an AI provider key |

Every AI call goes through one gateway: **Gemini by default**, with Groq, OpenRouter, OpenAI, Anthropic and local models (Ollama, LM Studio) supported, chosen per task in `config/llm.toml`.

---

## Quick start (terminal)

You need **Python 3.12+**, **[uv](https://docs.astral.sh/uv/)**, **ffmpeg** (for reels and clips), and a **Telegram bot token** from [@BotFather](https://t.me/BotFather).

```bash
git clone https://github.com/charleswereangoye/chronos-v1.git
cd chronos-v1

# 1. Install. `bot` = every agent; or pick groups: --extra markets --extra jobs ...
uv sync --extra bot
uv run playwright install --only-shell chromium   # the jobs and social agents render with it

# 2. Configure: Chronos Settings opens in your browser. The first time, it walks you
#    through each key (where to get it, with a Test button), the agents to switch on,
#    and your profile. After that it opens as Settings for everyday changes.
uv run python -m core.settings

# 3. Check: lists what's ready and what's missing, without printing any key
uv run python -m core.doctor

# 4. Run, then send /start to your bot in Telegram
uv run python orchestrator/telegram_orchestrator.py
```

Chronos Settings runs only on this computer (127.0.0.1, behind a one-time link) and never shows a saved key again. Open it any time to change keys, switch agents on or off, or edit your profile (contact details, skills, experience, projects, education and chat personas) without touching a file. Starting the bot before setup opens it too. Prefer editing by hand? `cp .env.example .env` works as before.

The minimum `.env` is `TELEGRAM_BOT_TOKEN`, `OWNER_TELEGRAM_ID` (your numeric Telegram ID: the bot answers no one else) and one AI key, for example `GEMINI_API_KEY`. Start with `DRY_RUN=true` to see what would be published without publishing it.

## Run with Docker or Podman

```bash
docker compose up -d --build        # or: podman-compose up -d --build
docker compose logs -f chronos_bot
```

The image installs the `bot` group. To add others, set the build argument, e.g. `EXTRAS="bot models"`. Your `.env`, `config/` and `data/` are mounted from the host, so settings and history stay outside the image.

---

## Settings

| File | What it holds | In git? |
|---|---|---|
| `.env` | Keys and switches (see `.env.example`, which documents each one) | no |
| `config/profile.toml` | You: contact details, career history, chat personas, data sources, agents switched off (`[agents] disabled = ["social"]`) | no |
| `config/llm.toml` → `config/llm.local.toml` | AI providers, models, order per task, daily call budget per agent | the shared file only |
| `config/markets.toml` → `config/markets.local.toml` | Symbols and how to size them (broker contract sizes differ: override yours), account currency, price source | the shared file only |
| `config/strategy.example.toml` → `config/strategy.toml` | Your trading strategy as settings, including the scan windows. The example is the author's SMC model | the example only |
| `config/models.toml` | The optional small models, pinned and checksummed | yes |

Local files override the shared ones key by key, so you only write what you change. Chronos Settings (`uv run python -m core.settings`) edits `.env`, the agent switches and your profile for you, and shows what's already saved. Saving the profile keeps a backup (`profile.toml.bak`). CVs still add your latest GitHub and LinkedIn on top of it.

## Telegram commands

| Command | |
|---|---|
| `/start` | the main menu |
| `/briefing` | the Daily Briefing |
| `/check_market SYMBOL` | a market scan, e.g. `/check_market EURUSD` |
| `/check_entry ...` | is this trade good? e.g. `/check_entry XAUUSD buy 2650 sl 2645 tp 2665` |
| `/journal` | how past setups played out |
| `/drafts` | reopen a social draft waiting for review |
| `/clip` | the media toolkit |
| `/tailor_cv` | tailor your CV to a job |
| `/cancel` | leave the current step |

## Optional small models

Small models run on your CPU, cost nothing per call and work offline. Each is optional: without it, Chronos falls back to rules or the AI provider and says so in the log. Nothing downloads on its own (unless `CHRONOS_AUTO_DOWNLOAD_MODELS=true`), and every file is checked against its checksum.

| Model | Does | Install |
|---|---|---|
| `prompt_injection` (bert-tiny, Apache-2.0, 5 MB) | catches hidden instructions in web pages and email | `uv sync --extra bot --extra models` then `uv run python -m core.models download prompt_injection` |
| `job_relevance` (all-MiniLM-L6-v2, Apache-2.0, 24 MB) | ranks job listings against your profile | `--extra models`, then `download job_relevance` |
| `voice_notes` (Whisper tiny, MIT, 78 MB + ~60 MB packages) | transcribes voice notes on your machine | `--extra voice`, then `download voice_notes` |
| OCR (RapidOCR, Apache-2.0, ~89 MB of packages, models included) | reads text in photos | `--extra ocr` |

Model credits and licences: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Install several at once with `uv sync --extra bot --extra models --extra voice --extra ocr`. **Always list every group you use**: `uv sync` removes packages from groups you leave out.

---

## Safety and privacy

- **Owner only.** The bot ignores everyone but `OWNER_TELEGRAM_ID`, in a private chat.
- **Approval before anything leaves.** Posts, reels, replies and trade ideas are drafts in a local database until you approve them. Nothing is emailed.
- **Analysis, not advice.** The markets agent never connects to a broker. Its levels come from code; the AI only explains them.
- **Outside text is untrusted.** Web pages, job listings, news, posts on X, emails and calendar titles are screened for prompt injection, and personal details in email (phone, card and account numbers, codes) are masked before any AI sees them.
- **Read-only inbox and calendar.** IMAP is opened with EXAMINE and messages fetched with PEEK: nothing is marked read.
- **Your data stays local.** Drafts, runs, the journal and AI call logs live in `data/chronos.db` (readable only by you). Back up by copying `data/`.

### Platform rules

Facebook and Instagram use the official Meta Graph API. Posting to X and refreshing from LinkedIn use your logged-in session (cookies): this is **opt-in and against those platforms' terms**, and they can lock or ban the account. It works for the author; decide for your own account. Leave the X and LinkedIn settings empty to keep them off. The cookie files live in `data/secrets/` (`x_cookies.json`, `linkedin_cookies.json`), readable only by you; files from older versions move there by themselves when the bot starts.

---

## Build on it

- **Add an agent:** [docs/WRITING_AN_AGENT.md](docs/WRITING_AN_AGENT.md): a folder with an `agent.toml` appears in the menu and the doctor automatically.
- **Contribute:** [CONTRIBUTING.md](CONTRIBUTING.md) and the rules in [docs/ENGINEERING_STANDARDS.md](docs/ENGINEERING_STANDARDS.md).
- **What changed:** [CHANGELOG.md](CHANGELOG.md).

```bash
uv run ruff check .                  # lint
uv run pytest -q                     # tests (no test touches a real account or API)
uv run python -m core.prompts check  # every prompt change has a new version
uv run python -m core.evals          # the prompts' test sets (add --live to run them on the real AI)
```

## License

Copyright (c) 2026 Charles Were Angoye.

Chronos is dual-licensed:

- **[AGPL-3.0](LICENSE), free.** Use it, change it, run it for yourself. If you share what you build on it, or let others use it over a network, you must publish your whole work under the AGPL-3.0 too, with its source.
- **[Commercial licence](COMMERCIAL.md), paid.** For closed-source products or private hosted services.

Using Chronos outside these terms is copyright infringement. The Chronos name and logo are not covered by either licence. Details: [NOTICE](NOTICE). Versions up to v1.0 were released under MIT, and copies of those keep their MIT rights.

Chronos builds on open-source libraries and models, credited in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Security issues: [SECURITY.md](SECURITY.md).
