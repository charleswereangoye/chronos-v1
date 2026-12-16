# Chronos engineering standards

One rulebook for **both** Chronos v1 and Chronos v2. A change that breaks a rule doesn't merge. Where possible a rule is enforced by a tool; the "Enforced by" column says which.

Chronos is an **AI assistant built from two kinds of models**:
- **LLMs we call** (Gemini, Groq, local Ollama models): text, reasoning, explanations.
- **Small models we train** (LightGBM, small neural nets exported to ONNX): narrow scoring tasks.

Each kind has its own lifecycle below. Everything else (code, tests, security, releases) is shared.

---

## 1. Repository and workflow

| Rule | Enforced by |
|---|---|
| `main` is always releasable. Work happens on short branches: `feat/…`, `fix/…`, `chore/…`, `ml/…` | Branch protection |
| Every change goes through a pull request with CI green | Branch protection (required checks) |
| Commit messages follow Conventional Commits (`feat(forex): …`) | commitlint in CI |
| One PR = one purpose, ideally under ~400 changed lines | Review |
| Architecture decisions are written down as short ADRs in `docs/adr/NNN-title.md` (context, decision, consequences) | Review |
| Versions follow SemVer; tags `vX.Y.Z` trigger a release with a changelog | Release workflow |
| Dependencies are pinned with a lockfile (`uv.lock`, `pnpm-lock.yaml`); Dependabot proposes updates weekly | CI + Dependabot |

## 2. Code quality

| Rule | Enforced by |
|---|---|
| Python 3.12, formatted and linted with `ruff` (including the `ASYNC`, `S` security and `B` bug rules) | CI |
| Type-checked with `pyright` (strict on new modules) | CI |
| TypeScript in strict mode, `eslint`, `tsc --noEmit` | CI |
| No business logic in clients (Telegram, web). Clients call the core | Review + import rule test |
| No blocking calls in async code; slow work goes to a worker or `asyncio.to_thread` | ruff `ASYNC` |
| All outbound HTTP has a timeout; tokens go in headers, never in URLs | ruff rule + review |
| Inputs and outputs of every core function are Pydantic models | Review |
| No dead code, stub modules or stray scripts in the repo root | Review |

## 3. Testing

| Layer | What it covers | Speed |
|---|---|---|
| Unit | Pure logic: risk guard, detectors, killzones, parsers, feature builders | Seconds, no network |
| Integration | Core functions with a temporary SQLite DB and mocked HTTP (`respx`) | Under a minute |
| LLM evals | Each LLM task against saved cases (recorded responses in CI, live weekly) | Under a minute in CI |
| Model checks | Each trained model against its held-out test set and baseline | Under a minute |
| End-to-end | One happy path per client (Telegram handler, web screen with Playwright) | A few minutes |

Rules:
- Every bug fix comes with a test that fails before the fix.
- Coverage gate starts at 70% and only goes up.
- Fixtures and mock data live only in `tests/`. A test asserts production code never imports from it.
- No test hits a real external API in CI, except the scheduled live-eval job.

## 4. Security and privacy

| Rule | Enforced by |
|---|---|
| Owner-only: Telegram ignores every user ID except `OWNER_TELEGRAM_ID`; the API needs the owner token and listens on localhost | Tests |
| No secrets or personal data in git: `.env`, `data/`, `*/state/`, `*.db`, media and PDFs are ignored | gitleaks + pre-commit hook |
| No default passwords or tokens. The app refuses to start if a required secret is missing | Startup check + test |
| Dependency vulnerabilities are checked | `pip-audit`, `pnpm audit` in CI |
| LLM output is untrusted: escaped in HTML (Jinja2 autoescape), validated by schema, never executed | Tests |
| Anything that leaves the machine (posts, messages, emails) is a Draft that needs approval | Policy layer + tests |
| Fail closed: missing or stale data stops the action with a clear reason. Never invent data | Tests |
| Kill switch per agent and a global `DRY_RUN` | Settings + tests |

## 5. LLM features (lifecycle)

1. **Define the task** with an input schema, an output schema (Pydantic) and what "good" means.
2. **Prompt as a file**: `agents/<agent>/prompts/<name>.toml`, with a `version`, reviewed like code. The code works out the values; the file holds the words (`core/prompts.py`). Changing the text bumps the version; `config/prompts.lock.json` and a CI step catch a change without a bump (`python -m core.prompts lock` after bumping).
3. **Model chosen in config**, never in code: `config/llm.toml` maps each task to providers in fallback order (Gemini first by default).
4. **Structured output only**: provider JSON mode with the schema; responses that don't validate are retried once, then fail.
5. **Test set**: saved cases per prompt in `agents/<agent>/evals/<name>.toml`, with checks (schema valid, required content, banned phrases, length, custom Python checks such as trade-level order). Each case has a good sample answer that must pass and, where possible, a bad one that must fail, so a check that catches nothing is reported. Today most prompts have 1-2 cases; grow them toward 10-30 as real failures are found.
6. **Ship only when the test sets pass.** CI runs them offline on every PR (`python -m core.evals`). Before merging a prompt or model change, run them against the real model (`python -m core.evals --live`): results go to `data/evals/` with prompt versions and models, for comparison.
7. **Log every call**: task, model, prompt version, tokens, latency, cost, success. Daily budget per agent.
8. **Deterministic first**: code produces the facts, the LLM explains them. An LLM never sets prices, levels, scores or dates.

## 6. Trained models (MLOps lifecycle)

1. **Problem card** before any code: the decision the model supports, the baseline it must beat, the metric, and the harm if it's wrong.
2. **Data**: built by a script from Chronos's own records (signal journal, job decisions, Meta insights). Each dataset is saved with a content hash and a datasheet (source, date range, row count, label definition).
3. **Splits respect time**: train on the past, validate and test on later data. No random splits for time-based data; no future information in features.
4. **Training** in `ml/<model>/train.py`, reproducible: fixed seeds, config file, pinned library versions. Experiments tracked locally with MLflow.
5. **Baseline first**: a rule or simple model (e.g. yesterday's range, logistic regression). The model ships only if it clearly beats the baseline on the test set.
6. **Export to ONNX** and serve with `onnxruntime`. Production never installs PyTorch.
7. **Registry**: `models/registry.yaml` lists each model's version, dataset hash, metrics, ONNX file checksum and status (`candidate`, `production`, `retired`).
8. **Model card** next to every model: intended use, data, metrics, limits, fairness/abuse notes where relevant.
9. **CI check**: loads the production model, runs it on the saved test set, and fails if metrics fall below the registered ones.
10. **Monitoring**: predictions are logged; a weekly job compares them with real outcomes and flags drift. A fallback (the baseline) runs when the model is missing or unsure.
11. **Decision boundary**: trading models only rank setups or add context. Detectors and the risk guard make the call, and nothing places trades.

## 7. Data and storage

- One database (SQLite with WAL to start; Postgres-ready through SQLModel). All schema changes go through Alembic migrations.
- All runtime files live under the ignored `data/` folder. Backups are a copy of that folder.
- Personal data (chat history, profile, CV) stays local and is never sent to training datasets that leave the machine.

## 8. Observability and reliability

- Structured JSON logs with a run ID on every line.
- Every action invocation is a Run record: input, status, logs, output, duration, LLM calls.
- `/health` reports DB, worker, scheduler, each provider and each model.
- Retries with backoff for network calls; idempotent actions so a retry can't double-post.
- Docker containers restart on failure; logs rotate.

## 9. CI/CD

| Trigger | Jobs |
|---|---|
| Pull request | lint, format check, types, unit + integration tests with coverage gate, LLM evals (recorded), model checks, gitleaks, dependency audit, Docker build |
| Merge to `main` | All of the above, then build and push a `main` image to GitHub Container Registry |
| Tag `vX.Y.Z` | Release: versioned images, GitHub Release with changelog |
| Weekly | Live LLM evals, model drift report, dependency updates |

No `|| true`, no skipped required jobs. A red check blocks the merge.

## 10. Definition of done (every PR)

- [ ] CI green, coverage not lower
- [ ] Tests added for new behaviour or the bug fixed
- [ ] Types and schemas updated; migration added if the DB changed
- [ ] Prompt version bumped and evals pass, if an LLM task changed
- [ ] Model card and registry updated, if a model changed
- [ ] No secrets, personal data or generated files in the diff
- [ ] Docs or ADR updated if behaviour or architecture changed
