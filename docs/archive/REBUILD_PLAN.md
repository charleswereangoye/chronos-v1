# Chronos rebuild: foundation plan

Written 2026-11-25 after reading the whole repo and the web-session handoff notes.
Status: **draft for your decisions** (see "Decisions needed" at the end). Nothing has been changed in the code yet.

---

## 1. Where the project stands today

About 9,000 lines of Python across 5 agents, one 2,078-line Telegram file that holds almost all the logic, JSON files for state, and Docker.

### Every handoff finding checked against the code: all confirmed

| # | Problem | Where I saw it |
|---|---|---|
| 1 | No owner check. Anyone who finds the bot can use it, and `/start` overwrites the scheduler's target chat | `orchestrator/telegram_orchestrator.py:820-837`, `orchestrator/scheduler.py:584` |
| 2 | Gold scanner invents candles at 2650 when Yahoo fails. The advisor's "deterministic fallback" then invents entry/SL/TP from ATR, so a fake setup can still reach `READY_FOR_HITL_REVIEW` | `regime_analyzer.py:229-239`, `advisor.py:22-100`, `forex_coordinator.py:83-89` |
| 3 | Your private chat history and Telegram ID are in the **public** repo (repo visibility is PUBLIC), in 2 commits, and the working copy has 56 more lines waiting | `agents/general_chat/state/chat_memory.json` |
| 4 | Blocking calls inside async handlers freeze the whole bot: sync Gemini calls, `time.sleep(2/3/5)`, MoviePy | `chat_agent.py:118,139`, `publisher_agent.py:215,332`, `shared/llm.py` (all sync) |
| 5 | CI always passes (`\|\| true` on lint and tests). **6 of 25 tests fail right now** (handoff said 5). `main_chronos.py` calls `run_news()`, `run_serious()`, `run()` which don't exist | `.github/workflows/ci.yml:51,63`, `orchestrator/main_chronos.py:50-62` |
| 6 | The LLM makes up trade levels. No code detects sweeps, FVGs, CHoCH/BOS or order blocks, even though `my_strategy.md` depends on them | `advisor.py` prompt |
| 7 | LLM is called every 5 minutes, 24/7, even though your strategy only trades London/NY killzones | `scheduler.py:675-679` |
| 8 | Meta: reels uploaded to catbox.moe (public, permanent), Graph API v19.0, token in URL, sleeps without timeouts | `publisher_agent.py:182-311` |
| 9 | X posting via twikit with your cookies (against X's rules; `requirements.txt` even lists `twifork` while code imports `twikit`) | `publisher_agent.py`, `research_agent.py`, `community_agent.py`, `analytics_agent.py` |
| 10 | LLM text put into HTML with `.replace("{{ quote }}", ...)`, no escaping | `publisher_agent.py:35,87,126` |
| 11 | Analytics scores are placeholders | `analytics_agent.py` |

### Extra things I found

- `shared/llm.py` calls Groq **twice** when Gemini fails (once inside each attempt, once at the end), and parses JSON by stripping text instead of using Gemini's JSON mode.
- State is spread across separate JSON files (`history.json`, `scheduler_state.json`, `chat_memory.json`, profile cache, setups kept only in `bot_data` memory). A restart loses pending approvals.
- `.gitignore` ignores `docs/`, so any docs folder you create won't be committed. That's why this file is at the repo root.
- Stub modules that do nothing: `application.py`, `cv_parser.py`, `phone_connector.py`, `community_agent.py` (reply is commented out).
- 6 stray root scripts (`test_*.py`, `patch_clip.py`, `run_scout.py`) that aren't part of the test suite.
- `chartvid.py` and `specs/liquidity_sweep_gold.json` from the web session **aren't on this machine**. You'll need to download them from that session if you want to keep the video engine.

### Worth keeping (port these, don't rewrite)

`BaseAgent`/`AgentResult` pattern · LLM key rotation + Groq fallback (after fixing it) · approve/edit/reject review step · `risk_guard.py` · `calendar_monitor.py` · atomic writes + DRY_RUN · job board fetchers + CV/cover-letter PDF pipeline · `my_strategy.md` · the chartvid engine.

---

## 2. The core idea: one brain, many faces

The main reason the current version keeps breaking: **the logic lives inside the Telegram handlers.** Adding a web UI on top of that would mean writing everything twice. So the rule for the rebuild is:

> **All logic lives in one core service. The web dashboard and the Telegram bot are thin clients. They only display things and send requests.**

```mermaid
graph LR
    subgraph Clients
        WEB["Web dashboard<br/>Next.js · localhost:3000"]
        TG["Telegram bot<br/>thin client"]
    end

    subgraph Core["Chronos Core (Python) · localhost:8000"]
        API["HTTP API + live events<br/>FastAPI · REST + SSE"]
        BRAIN["Chronos agent<br/>LLM with tool calling"]
        REG["Action registry<br/>every agent capability, typed"]
        POL["Policy layer<br/>owner auth · DRY_RUN · kill switches · approval gate"]
        Q["Job queue + scheduler"]
        W["Workers<br/>run slow/blocking work"]
        LLM["LLM gateway<br/>Gemini JSON mode · key rotation · Groq fallback · usage log"]
        DB[("Database<br/>SQLite → Postgres later")]
        FILES[("Artifact store<br/>images · videos · PDFs")]
    end

    WEB --> API
    TG --> API
    API --> BRAIN
    API --> REG
    BRAIN --> REG
    REG --> POL --> Q --> W
    W --> LLM
    W --> DB
    W --> FILES
    API --> DB
```

### Why Python for the core and Next.js only for the UI

- Your agents, market data, video engine (Pillow/ffmpeg/edge-tts), Playwright PDFs and job scrapers are all Python already, and Python's libraries for these jobs are better.
- Next.js is your strongest front-end skill, so the dashboard will be good.
- **Don't put business logic in Next.js API routes.** Next.js only talks to the core. That way Telegram and the web always behave the same.

### The contract that stops things breaking

FastAPI produces an **OpenAPI schema** automatically from Pydantic models. The web app generates its TypeScript client from that schema (`openapi-typescript`). If the Python side changes a field, the TypeScript build fails right away instead of failing silently at runtime. CI checks that the generated client is up to date.

---

## 3. The foundation: 8 building blocks

Every feature you add later is just a combination of these. Get these right once, and new agents slot in without touching the clients.

### 3.1 Action registry (the most important piece)

Each agent declares its capabilities as typed **actions**:

```python
@action(
    agent="forex",
    name="scan_gold",
    input=ScanInput,          # Pydantic model
    output=ScanResult,
    side_effect=False,        # True → must go through approval
    slow=True,                # True → runs in a worker, not in the request
)
async def scan_gold(inp: ScanInput, ctx: RunContext) -> ScanResult: ...
```

From that single declaration you get, automatically:
- an API endpoint `POST /actions/forex.scan_gold`
- a form on the web dashboard (generated from the input schema)
- a button/command in Telegram
- a tool the Chronos agent can call in chat
- a Run record with logs, timing and cost

Adding a new agent becomes: write a folder with actions. **No edits to the bot or the web app.**

### 3.2 Runs (every action invocation is recorded)

`Run { id, action, input, status (queued/running/succeeded/failed/cancelled), progress, logs, output, artifacts, llm_calls, started_at, finished_at }`

You can see every run on the web, retry failed ones, and debug from the logs. That's what makes the system feel solid.

### 3.3 Approvals (one inbox, two clients)

Anything that touches the outside world (posting, sending email, publishing a video, a trade alert) produces a **Draft**, never an immediate action.

`Draft { id, kind, preview (text/image/video), payload, status (pending/approved/edited/rejected/expired), decided_via (web/telegram), decided_at }`

- Stored in the database, so it survives restarts (today it's lost from `bot_data`).
- Approve from the web or from Telegram. Both see the same inbox, and whichever you use first wins.
- Drafts that are only valid for a short time (trade alerts) expire.

### 3.4 Job queue + workers + scheduler

- The API never does slow work itself. It queues a job and returns a Run ID immediately.
- A separate **worker process** picks up jobs. Blocking code (MoviePy, ffmpeg, sync SDKs) runs in a thread pool there. This fixes problem 4 for good.
- **Scheduler** (APScheduler, stored in the DB): schedules are data you can edit, pause and see on the dashboard. Each schedule can have a **gate**, e.g. "only during London/NY killzones, Mon–Fri" (fixes problem 7).
- Zero cost: the queue is a database table, no Redis needed. If you outgrow it later, you can swap in arq or Celery behind the same interface.

### 3.5 Live events

The core publishes events (`run.progress`, `run.finished`, `draft.created`, `alert`) on one internal bus.
- The web dashboard subscribes over **Server-Sent Events** for live updates.
- The Telegram bot subscribes and pushes notifications to **you only**.

### 3.6 LLM gateway

One module that every agent goes through:
- async, with timeouts on every call
- Gemini **structured output** (`response_schema` = Pydantic model), so there's no text cleanup or invented fields
- key rotation, then Groq fallback **once**
- every call logged (agent, model, tokens, latency, ok/fail) → a "LLM usage" panel so you can see when you're getting close to free-tier limits
- daily budget per agent, so a runaway loop can't burn through your quota

**Rule: deterministic first.** Code computes facts (levels, scores, dates). The LLM only writes text and explanations from those facts. Never the other way round.

### 3.7 Storage

- **SQLite** (WAL mode) via SQLModel + Alembic migrations. One file, zero cost, backed up by copying it. Switch to Postgres later by changing `DATABASE_URL`.
- Tables: `runs`, `drafts`, `schedules`, `conversations`, `messages`, `artifacts`, `llm_calls`, `settings`, plus per-agent tables (`trade_signals`, `job_matches`, `posts`, ...).
- Files go in `data/artifacts/` with a DB row each. The whole `data/` folder is gitignored, so **nothing personal can be committed again.**

### 3.8 Policy and security layer

- **Owner only.** Telegram: messages from any user ID other than `OWNER_TELEGRAM_ID` are ignored. Web: the core listens on `127.0.0.1` only, with a single owner login (password hash in `.env`, session cookie). Bot → core: a shared API token.
- `DRY_RUN` and **per-agent kill switches** you can toggle from the dashboard.
- **Fail closed.** If data is missing or stale, the action fails with a clear reason. It never invents a fallback (fixes problem 2).
- Secrets only in `.env`. Tokens go in headers, never in URLs. All outbound HTTP has timeouts.
- Templates use Jinja2 with autoescape (fixes problem 10).

---

## 4. The big agent: "Chronos"

On top of the registry sits one conversational agent, the thing you chat with on both the web and Telegram.

- It's an LLM with **tool calling**. Its tools are the registered actions.
- Read-only actions (scan the market, find jobs, summarise news) it can run straight away.
- Side-effect actions (post, send, publish) **always go through an approval Draft**. The agent can't skip this, because the policy layer enforces it, not the prompt.
- Conversation memory lives in the DB, one thread per conversation, shared across web and Telegram.
- Your bio/persona moves out of code and into a `profile` settings record you edit on the dashboard.

That gives you: "Chronos, check gold for the London session and if there's a setup, make a lesson video about it" → it runs the scan, renders the video, and puts it in your approval inbox.

---

## 5. Agents in the new structure

| Agent | Keeps | Changes |
|---|---|---|
| **Chat** | Gemini voice notes + images, personas | async, memory in DB, no personal data in code |
| **Forex (gold)** | `risk_guard`, `calendar_monitor`, strategy doc | New **deterministic SMC detectors**: swings, BOS/CHoCH, FVG, order blocks, liquidity sweeps, each unit-tested on saved candle fixtures. Market data provider fails closed and checks how fresh the data is. Killzone gate. LLM only explains a setup the detectors found. Signals are alerts for you to review, not trade execution. Journal of every signal and its outcome, so you can measure the 20–30 trade cohorts your strategy asks for |
| **Media / social** | Templates, review flow | Meta Graph API at a current version with tokens in headers, no catbox (Meta reads the file from a **resumable upload** instead). X: official API or a "copy to clipboard + open X" manual step, no cookies. Real Meta insights for analytics |
| **Video studio** | chartvid engine | "Lesson video" action: LLM writes the spec → engine renders → preview in the dashboard → approve → publish. Uses the same SMC detector output as the forex agent, so videos explain real charts |
| **Jobs** | Board fetchers, profile synthesis, CV + cover-letter PDFs | Matches stored in DB with status (new/saved/applied/rejected), deduplicated |
| **Daily brief** | Email agent idea | Built from real data in the DB (pending drafts, today's killzones and news, new job matches, failed runs), not an LLM guessing |

---

## 6. Web dashboard: screens

Design these as wireframes **while** building the core foundation (phase 1), because the screens and the data model shape each other.

1. **Home / Today**: pending approvals count, next killzone + news events, latest signals, scheduler status, failed runs, LLM quota left.
2. **Chat**: talk to Chronos; tool calls shown inline as cards (running / done / needs approval).
3. **Approvals inbox**: preview each draft (text, image, video player, trade card), approve / edit / reject.
4. **Agents**: one page per agent, with its actions as auto-generated forms, its recent runs and its settings.
5. **Runs**: searchable history, live logs, retry.
6. **Schedules**: list, toggle, edit times and gates, "run now".
7. **Library**: all generated images, videos, PDFs.
8. **Trading journal**: signals with chart snapshots, outcome, cohort stats.
9. **Settings**: profile/persona, API key health (configured / working / quota), DRY_RUN, kill switches.

**Telegram stays small on purpose:** chat with Chronos, approve/reject buttons on drafts, alerts, and a handful of quick commands. Anything detailed gets a link to the dashboard page.

Suggested web stack (all free): Next.js App Router + TypeScript, Tailwind + shadcn/ui, TanStack Query for API data, generated OpenAPI client, SSE for live updates.

---

## 7. Repository layout

Monorepo, same GitHub repo, built on a new branch so the old version stays usable until the new one replaces it.

```
chronos/
├── core/                     # Python: the brain
│   ├── chronos_core/
│   │   ├── api/              # FastAPI routers (actions, runs, drafts, chat, events, settings)
│   │   ├── registry/         # @action decorator, discovery
│   │   ├── runtime/          # job queue, worker, scheduler, event bus
│   │   ├── policy/           # auth, approvals gate, kill switches, DRY_RUN
│   │   ├── llm/              # gateway, providers, usage log
│   │   ├── db/               # models, migrations (alembic)
│   │   └── brain/            # Chronos conversational agent
│   ├── agents/
│   │   ├── chat/  forex/  media/  video/  jobs/  brief/
│   │   │   (each: actions.py, logic modules, tests/)
│   └── tests/
├── bot/                      # Python: Telegram thin client
├── web/                      # Next.js dashboard
├── data/                     # gitignored: sqlite db, artifacts, caches
├── docker-compose.yml        # core-api, core-worker, bot, web
├── .github/workflows/ci.yml  # tests that actually fail the build
└── README.md
```

Tooling: `uv` for Python deps (lockfile), `ruff` + `pyright`, `pytest`; `pnpm`, `eslint`, `tsc` for web; `pre-commit` so no state files or secrets get committed.

---

## 8. Build order

Each phase ends with something working and tests passing in CI.

**Phase 0: Clean up and make safe (do this first, ~1 session)**
- Remove `chat_memory.json` from the repo and purge it from git history (rewrites history → force push; needs your OK).
- Add the owner check to the current bot so it's safe while the rebuild happens.
- Tag the current state `v0-legacy`.
- Make CI honest (remove `|| true`) on the new branch.
- Get `chartvid.py` + specs from the web session into the repo.

**Phase 1: Core foundation + UI wireframes**
- `core/` skeleton: config, DB + migrations, action registry, runs, drafts, job queue + worker, event bus, LLM gateway, owner auth.
- One trivial demo agent (`system.ping`, `system.health`) to prove the whole path: API → queue → worker → event → client.
- Wireframes for the 9 screens.

**Phase 2: Web shell**
- Next.js app with layout, auth, generated client, Home, Runs, Approvals, Settings, working against the demo agent.

**Phase 3: Telegram thin client**
- Owner-only bot: chat, approvals with buttons, alerts. No logic in the bot.

**Phase 4: Port agents, one at a time** (each = actions + tests + its dashboard page)
1. Chat + the Chronos brain (proves tool calling + approvals)
2. Jobs (simple, mostly fetching, quick win)
3. Forex: data provider → SMC detectors with fixtures → killzone schedule → signal journal
4. Video studio (chartvid) + Media/Meta publishing
5. Daily brief

**Phase 5: Hardening**
- Backups of `data/`, health checks, restart on crash, log rotation, Docker compose for the full stack, README rewrite.

---

## 9. Ground rules (to keep it from breaking later)

1. Logic only in `core/`. Clients never decide anything.
2. Every capability is a typed action. No hidden code paths.
3. Anything that leaves the machine goes through an approval draft.
4. Deterministic code makes decisions; the LLM explains.
5. Fail closed with a clear reason; never invent data.
6. No blocking work in the API or the bot.
7. Nothing personal in git: all state in gitignored `data/`, checked by pre-commit.
8. CI must be able to fail. Every new action comes with a test.
9. Schema changes go through migrations; API changes regenerate the TS client.

---

## 10. Decisions needed from you

1. **Stack:** Python core + Next.js UI (recommended above), or all TypeScript?
2. **Database:** SQLite to start (recommended, zero setup), or Postgres in Docker from day one since you already know it?
3. **Git history purge** for `chat_memory.json`: OK to rewrite history and force-push `main`? (Anyone who cloned the repo keeps the old copy, but it removes it from GitHub.)
4. **X/Twitter:** official API, manual "copy and open" step, or drop X?
5. **chartvid.py:** can you grab it and the spec files from the web session?
