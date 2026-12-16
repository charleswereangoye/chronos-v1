# Chronos v1 recovery plan

Written 2026-12-16. Status: Phase 0 done; the rest is a draft for your decisions (see the end).

## The decision

Think of this as one product line with two releases, built to the same rulebook: [ENGINEERING_STANDARDS.md](ENGINEERING_STANDARDS.md).

| | Chronos v1 (public, this repo) | Chronos v2 (private) |
|---|---|---|
| Role | The hardened, working assistant: Telegram, agents, models | The full product: core API + web dashboard + Telegram |
| When | Now (Phases 0–7 below) | After v1 reaches v1.1 **and** your 3 screen designs are done |
| Approach | Fix in place, one tested PR at a time | Keep v2's architecture, port v1's hardened agents and models into it, replace mock UI with your designs |

- **Unarchive the GitHub repo** so it can take commits again. It stays public. *(Done.)*
- **Fix v1 in place**, one small, tested change at a time. No big-bang rewrite.
- The website gets designed **in Figma first** (3 key screens, from the prompts in `docs/FIGMA_PROMPTS.md`), then built from those designs. No more generated-looking UI.

### Milestones

| Tag | Repo | What's true when it's tagged |
|---|---|---|
| `v1.0` | v1 | History clean, repo reopened *(done)* |
| `v1.1` | v1 | Lighter install, honest CI with all gates, logic out of Telegram, all agents fixed |
| `v1.2` | v1 | LLM evals, model config, local models (Phase 6) |
| `v1.3` | v1 | First trained models in production with model cards (Phase 7) |
| `v2.0` | v2 | Same standards; web dashboard from your designs on real data; v1's agents and models ported |

### v2 plan (after v1.1 and your designs; v1.2–v1.3 work is ported as it lands)

1. Apply the standards to v2: honest CI, gitleaks, coverage gate, no default token, no mock fallbacks in production code.
2. Port v1's hardened agents, prompts, evals and ONNX models into `core/chronos_core/agents/`.
3. Build the web from your 3 designed screens; build the other 4 from the same components. Every screen on real API data from day one.
4. Turn the Telegram client into a real thin bot on the same API.
5. Replace keyword routing with the intent model + LLM tool calling.
6. v1 then becomes a frozen reference again, with a link to v2.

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

### Phase 6: Local open-source models (after Phase 3)

Goal: use small open models where they are good enough, so Chronos depends less on free-tier quotas and keeps working if a provider changes its terms. Gemini stays for the heavy reasoning.

**Built to last, not tied to any model:**
- Models are picked per *task* in one config file (`models.yaml`: `route_intent: ollama/qwen3:4b`, `forex_thesis: gemini/...`). Code asks for a task, never a model name.
- One gateway with providers behind it: Gemini, Groq, Ollama. Fallback order is config too.
- A model only changes after it passes that task's evals (Phase 4). Swapping in next year's better model is a config change plus a green eval run.
- Pin exact model versions (Ollama tag/digest, Hugging Face revision) so results don't drift silently.
- Ollama runs as its own container, so the main image stays small. Local models are an optional install group, `chronos[local]`.

**Where small models fit** (this laptop: 14 GB RAM, no dedicated GPU, so 1–4B models on CPU):

| Task | Model type | Example |
|---|---|---|
| Voice notes to text | Speech-to-text | faster-whisper (small) |
| Narration for reels | Text-to-speech | Kokoro (82M), KittenTTS (~25 MB) |
| Route chat to the right agent, tag jobs, short summaries, JSON extraction | Small LLM | Qwen3 / Gemma 3 at 1–4B via Ollama |
| Job matching, searching chat memory | Embeddings | a small embedding model in SQLite (sqlite-vec) |
| Fallback when Gemini quota runs out | Small LLM | same as above, replaces most Groq use |
| Gold volatility context | Time-series foundation model | Chronos-Bolt, TimesFM 2.5 |

**Rules for forex:** a forecasting model may only add *context* (expected volatility or range for the session). It never creates a signal or sets levels; the SMC detectors and risk guard still decide. It must beat a simple baseline (yesterday's range) in a backtest before it is shown at all.


### Phase 7: Our own small neural networks

Small models we train ourselves on Chronos's own data: a few hundred KB to a few MB each, running in milliseconds on the CPU. Usually they beat a big LLM on one narrow task, cost nothing per call, and give the same answer every time.

| Model | Task | Trained on | Type |
|---|---|---|---|
| Setup scorer | Probability a detected gold setup reaches target before stop ("meta-labeling") | Signal journal + historical candles | Gradient boosting (LightGBM), then a small 1D-CNN to compare |
| Volatility model | Expected range for the next session | Historical candles | Small LSTM/GRU or LightGBM, vs the previous day's range as baseline |
| Intent router | Which agent should handle a chat message | Your past messages, labelled | Fine-tuned MiniLM / DistilBERT (~20–60 MB), or embeddings + logistic regression |
| Job relevance | Whether a listing fits you (0–100) | Jobs you saved vs rejected | Embeddings + small MLP |
| Post performance | Expected reach of a draft before you approve it | Real Meta insights | LightGBM on caption/time/format features |

**ML standards they follow:**
- Training happens offline in `ml/` (PyTorch, scikit-learn, LightGBM). Production loads only **ONNX** files through `onnxruntime`, so the app doesn't install PyTorch and stays light.
- Each model has a **model card** (data, date range, metrics, known limits) and a version, stored in a small registry (`models/registry.yaml` + MLflow run locally for experiments).
- Training data is versioned (a dataset hash recorded with each model). Splits respect time (train on the past, test on the future), so no look-ahead leaks.
- A model ships only if it beats a simple baseline on held-out data. CI re-runs that check on a saved test set.
- Live predictions are logged; a weekly job compares them with outcomes and flags drift.
- Every model has a fallback when it's missing or unsure: the rule-based behaviour it replaced.
- The setup scorer and volatility model only rank and add context. The detectors and risk guard still decide.

Order: intent router first (quick, replaces keyword matching), then job relevance, then the forex models once the signal journal has enough outcomes (a few hundred at least).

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
