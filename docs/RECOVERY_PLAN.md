# Chronos v1 recovery plan

Written 2026-12-16. Status: **draft for your decisions** (see the end). Nothing in the code or on GitHub has been changed yet.

## The decision

- **Keep going with v1** (this repo). Stop work on `chronos-v2`. Leave it private as a reference; we will copy in a few good pieces (SMC detectors, killzone gate, Meta resumable upload, LLM gateway) instead of rebuilding.
- **Unarchive the GitHub repo** so it can take commits again. It stays public.
- **Fix v1 in place**, one small, tested change at a time. No big-bang rewrite.
- The website gets designed **in Figma first** (3 key screens, from the prompts in `docs/FIGMA_PROMPTS.md`), then built from those designs. No more generated-looking UI.

Your Google Drive has no Chronos documents, so this file and `REBUILD_PLAN.md` are the only plans.

## A word on "ML standards"

Chronos doesn't train models. It *calls* models (Gemini, Groq). So the standards that apply are those for **LLM applications** (often called LLMOps), not model training. In practice that means:

| Standard | What it means for Chronos |
|---|---|
| Structured outputs | The model returns JSON that a Pydantic schema validates. No string-stripping, no guessed fields |
| Deterministic first | Code computes facts (prices, levels, dates, scores). The LLM only writes text about those facts |
| Prompts are code | Prompts live in versioned files (`prompts/forex_thesis.v2.md`), not inline strings. A change to a prompt is reviewed like a code change |
| Evals | Each LLM feature has a small saved test set (10–30 inputs with expected properties). CI runs them against recorded responses; a weekly job runs them live |
| Tracing and cost | Every LLM call is logged: agent, model, prompt version, tokens, latency, success. Daily budget per agent |
| Guardrails | Fail closed on missing or stale data. Anything that leaves the machine needs your approval. Escape all LLM text before it goes into HTML |
| Model config, not model code | Model names, temperatures and fallbacks live in one config file, so a model change is one line and shows up in the eval results |
| Privacy | No personal data in git, ever, enforced by tools, not by memory |

## How we stop the old problems from coming back

Promises don't work; checks do. Each problem gets a check that fails automatically:

| Old problem | The check that prevents it |
|---|---|
| Private chat history committed | `gitleaks` secret scan + a pre-commit hook that rejects any file under `*/state/`, `data/`, `*.db`, `*.mp4`, `*.pdf` |
| CI always green (`\|\| true`) | Branch protection on `main`: CI must pass before a merge. No `\|\| true` allowed (a CI step greps the workflow for it) |
| Methods called that don't exist | `pyright` type checking in CI (it already has a config, but CI never ran it) |
| Fake candles / fake jobs | Fixtures only exist under `tests/`. A test asserts that the production code never imports from `tests/` |
| Bot open to anyone | A test that sends a message from a non-owner ID and asserts it is ignored |
| Blocking calls freeze the bot | `ruff` rule `ASYNC` enabled (flags `time.sleep`, sync HTTP inside `async def`) |
| Unescaped LLM text in HTML | Jinja2 with autoescape only; a test renders a template with `<script>` in the input |
| Dependencies drifting | `uv.lock` committed; Dependabot opens weekly update PRs; `pip-audit` in CI |

## Phases

Each phase ends with CI green and a tag. Rough sizes assume a session of a few hours.

### Phase 0: Unlock and make safe (1 session)

1. Unarchive `charleswereangoye/chronos` on GitHub.
2. Purge `agents/general_chat/state/chat_memory.json` from all history with `git filter-repo`, then force-push. The repo has 0 forks and 1 star, so this is low impact. GitHub may keep cached views of old commits for a while; we can ask GitHub Support to purge them.
3. Tag the current state as `v1.0-archived` *before* the rewrite (locally), and `v1.0` after.
4. Run `gitleaks` across the full history to make sure nothing else leaked (I checked by file name: `chat_memory.json` is the only state file ever committed, and `.env` never was).
5. Fix `.gitignore` so `docs/` can be committed; move the plans into `docs/`.
6. Turn on branch protection for `main`.
7. Replace the README's "archived" banner and its marketing copy ("Enterprise-Grade", "near-zero operational overhead") with plain wording about what it does and what's planned.

### Phase 1: Make it lighter (1 session)

Right now the Docker image installs everything for every agent, including Chromium (~400 MB) and MoviePy.

- Move to `uv` + `pyproject.toml` with a lockfile. Pin versions.
- Split dependencies into optional groups: `chronos[forex]`, `chronos[jobs]`, `chronos[media]`, `chronos[chat]`. Install only the agents you run.
- Remove unused packages: `openai` (never imported), and `twifork` (the code imports `twikit`; the mismatch means the install isn't what runs).
- Replace MoviePy with direct `ffmpeg` calls (v2's chartvid already does this). This removes the `numpy`/`scipy` weight if nothing else needs it.
- Multi-stage Docker build; a slim image without Chromium for the agents that don't render HTML.
- Delete dead code: the stub modules (`application.py`, `cv_parser.py`, `phone_connector.py`, `community_agent.py`), the stray root scripts (`test_*.py`, `patch_clip.py`, `run_scout.py`), and the tracked `orchestrator/temp_telegram_video.mp4` if present.
- Goal to measure: image size and cold start time before vs after.

### Phase 2: Pull the logic out of Telegram (2–3 sessions)

This is the root cause in v1. `telegram_orchestrator.py` (2,078 lines) holds the logic, so every change breaks something.

- Create `chronos/core/` with plain async functions per agent (`forex.scan()`, `jobs.find()`, `media.render_post()`), each with Pydantic inputs and outputs.
- The Telegram file becomes a thin layer that calls those functions and formats the results. Move one menu at a time; the bot keeps working throughout.
- One SQLite database (via SQLModel) replaces the scattered JSON files: approvals, runs, LLM calls, chat memory, job matches, signals. Pending approvals survive restarts.
- Blocking work (Gemini sync calls, ffmpeg, Meta uploads) moves into `asyncio.to_thread` or a small worker.
- This also prepares the API the website will need (Phase 5), without building it yet.

### Phase 3: Fix correctness, agent by agent (3–4 sessions)

Order chosen by risk:

1. **Forex:** port v2's SMC detectors (swings, BOS/CHoCH, FVG, order blocks, sweeps) with saved candle fixtures; killzone gate so the LLM only runs in London/NY sessions; the LLM explains, never sets levels; signal journal in the DB.
2. **Chat:** async calls, memory in DB, your bio in a settings record instead of code.
3. **Media:** Meta Graph API at a current version with tokens in headers and resumable upload (no catbox.moe); X decision (see below); real Meta insights for analytics.
4. **Jobs:** matches stored and deduplicated, with status (new/saved/applied).

Every fix comes with a test that would have caught the bug.

### Phase 4: CI/CD (built up from Phase 0; finished here)

GitHub Actions, all free for a public repo:

```
on: pull_request, push to main
  lint        ruff check + ruff format --check
  types       pyright
  test        pytest --cov, fail under 70% coverage (raise over time)
  evals       run LLM evals against recorded responses (no API keys needed)
  security    gitleaks, pip-audit
  build       docker build (slim + full images)

on: tag v*
  release     build and push images to GitHub Container Registry (ghcr.io)
              create a GitHub Release with the changelog

weekly (cron)
  live-evals  run evals against the real Gemini API with a CI-only key
              (stays under the free tier: ~30 calls)
```

Tests are organised as:
- `tests/unit/`: pure logic (risk guard, detectors, killzones, parsers). Fast, no network.
- `tests/integration/`: core functions with a temporary SQLite DB and mocked HTTP (`respx`).
- `tests/evals/`: LLM features against saved cases.
- `tests/fixtures/`: saved candles, job listings, recorded LLM responses.

"CD" here means: tag a version, get a published image. Deploying it is `docker compose pull && docker compose up -d` on whatever machine runs the bot. We can automate that later if you get a server.

### Phase 5: Website (after Phase 2, can overlap with 3)

1. You design 3 key screens (Today, Approvals, Runs) in UX Pilot using `docs/FIGMA_PROMPTS.md`; the other 4 reuse their components.
2. We add a small FastAPI layer over `chronos/core/` (owner token, localhost only).
3. We build the Next.js app from your Figma frames, screen by screen, each wired to real API data from the start. **No hardcoded sample data in the app**: empty states instead.
4. Rules against generated-looking UI: no gradient text, no glass blur, no emoji as icons, no "AI-powered" copy, no stat cards with invented numbers, one accent colour, real labels taken from the code.

## Definition of done for v1.1

- Repo unarchived, history clean, branch protection on.
- CI cannot pass with failing tests; all jobs green.
- Image size cut substantially (target: under half of today's).
- Telegram file under 500 lines, holding no business logic.
- Forex signals come only from detectors; no fake data anywhere outside `tests/`.
- Website screens match your Figma designs and show only real data.

## Decisions needed from you

1. **Unarchive now?** Needed before anything can be pushed.
2. **History rewrite + force-push** to remove `chat_memory.json`: OK?
3. **X/Twitter:** official API (paid for posting at most tiers), a manual "copy and open X" step, or drop X?
4. **Which agents do you actually use day to day?** Any you don't can be removed rather than fixed, which makes it lighter still.
