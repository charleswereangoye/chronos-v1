# Contributing to Chronos

Thanks for helping. Chronos is maintained by one person, so small, focused pull
requests with tests are the easiest to review and merge.

Please follow the [Code of Conduct](CODE_OF_CONDUCT.md). The rules every change follows are in
[docs/ENGINEERING_STANDARDS.md](docs/ENGINEERING_STANDARDS.md); this page is the short version.

## Licence of your contribution

Chronos is dual-licensed: [AGPL-3.0](LICENSE) for everyone, and a [commercial licence](COMMERCIAL.md)
for closed-source use (see [NOTICE](NOTICE)). So that both stay possible, by opening a pull request
you agree that:

- the work is yours to give (you wrote it, or you have the right to submit it);
- it is licensed to the project under the AGPL-3.0; and
- you grant Charles Were Angoye a perpetual, worldwide, royalty-free right to also license it
  under other terms, including commercial ones. You keep the copyright to your work.

Sign off each commit to confirm this (`git commit -s`). That adds a `Signed-off-by:` line with
your name.

## Set up

```bash
git clone https://github.com/<your-username>/chronos-v1.git
cd chronos-v1
uv sync --all-extras                              # every agent and optional model; `uv sync` uninstalls any group you leave out
uv run playwright install --only-shell chromium
cp .env.example .env
cp config/profile.example.toml config/profile.toml
```

## Before you open a pull request

These are the checks CI runs. All must pass:

```bash
uv run ruff check .
uv run pytest -q
uv run python -m core.prompts check   # changed a prompt? bump its version, then: python -m core.prompts lock
uv run python -m core.evals           # the prompts' test sets, offline
uv lock --check                       # changed dependencies? run `uv lock` and commit uv.lock
uv run python -m core.licences        # changed dependencies? their licences must fit AGPL-3.0 + commercial
npx --yes pyright@1.1.414             # types (settings in pyrightconfig.json); must report 0 errors
```

CI also runs a secret scan (gitleaks) and builds the Docker image.

## What a good change looks like

- **One change per pull request**, titled in [Conventional Commits](https://www.conventionalcommits.org/) style: `feat(markets): ...`, `fix(jobs): ...`, `docs: ...`.
- **Tests come with it.** Every bug fix gets a test that fails without the fix. Tests never call a real API or touch a real account: replace network calls with `monkeypatch` (see `tests/conftest.py`).
- **LLM features** use the gateway (`core.llm`, or `shared.llm` for agents), a prompt file with a version, a schema for JSON answers, and a small test set in the agent's `evals/` folder. An LLM never produces a number the user acts on: code computes it.
- **No personal data in git.** Names, emails, phone numbers and keys live in `config/profile.toml`, `.env` or the database, which are all git-ignored. A test fails if a phone number or a non-example email appears in a tracked file. Use `example.com` addresses in fixtures, and put fixtures in `tests/fixtures/` (the `data/` folder name is git-ignored everywhere).
- **Outward actions wait for approval.** Anything that posts, sends or publishes becomes a draft first.
- **New dependencies** go in an optional install group in `pyproject.toml`, with a license that's MIT, Apache or BSD. Small models need an entry in `config/models.toml` with a pinned revision and checksums.

## Adding an agent

See [docs/WRITING_AN_AGENT.md](docs/WRITING_AN_AGENT.md).

## Reporting problems

- Bugs and ideas: open an issue.
- Security problems: **don't open a public issue**. See [SECURITY.md](SECURITY.md).
