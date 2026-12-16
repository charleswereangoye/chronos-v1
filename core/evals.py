"""Test sets for the prompts: saved example inputs plus checks on the answers.

Each test set sits next to its agent, in agents/<folder>/evals/<prompt name>.toml:

    prompt = "social.critic"
    schema = "agents.social_agent.schemas:CriticVerdict"   # optional: the answer is JSON
    temperature = 0.2                                        # optional

    [[cases]]
    id = "preachy_quote_is_rejected"
    vars = { image_quote = "...", x_post_text = "...", meta_caption = "...", archetype = "WICK_VICTIM" }
    checks = [{ type = "json_fields", expect = { pass = false } }]
    sample_answer = '''{"pass": false, "feedback": "Too preachy"}'''   # a good answer: must pass
    bad_answer = '''{"pass": true, "feedback": ""}'''                   # optional: must fail

Two ways to run:

    python -m core.evals             # offline: no network. Renders every case and runs the
                                     # checks on the hand-written sample and bad answers. This
                                     # proves the cases and checks are sound; it is what CI runs.
    python -m core.evals --live      # sends every case to the configured LLM and checks the
                                     # real answers. Uses API calls (and data): run it before
                                     # shipping a prompt or model change.

Add --prompt social.critic to run one test set. Live results are saved to
data/evals/<time>.json with the prompt versions and models, so two runs can be compared.

Check types (``field`` picks one key of a JSON answer; without it the whole answer is checked):
    json_fields   expect = {...}        the answer has these values (nested tables compare as a subset)
    contains      values = [...]        every value appears (case-insensitive)
    not_contains  values = [...]        no value appears (case-insensitive)
    max_chars     value = N             at most N characters
    min_chars     value = N             at least N characters
    matches       pattern = "..."       the regex matches somewhere
    not_matches   pattern = "..."       the regex matches nowhere
    equals        value = "..."         equal after trimming spaces (case-insensitive)
    python        ref = "module:func"   func(answer, vars) returns None when it passes, else the reason
"""

from __future__ import annotations

import argparse
import importlib
import json
import re
import sys
import time
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from core import prompts

ROOT = prompts.ROOT
CHECK_TYPES = {"json_fields", "contains", "not_contains", "max_chars", "min_chars", "matches", "not_matches", "equals", "python"}


class EvalError(Exception):
    """A test set file is invalid."""


@dataclass
class Case:
    id: str
    vars: dict[str, Any]
    checks: list[dict[str, Any]]
    sample_answer: str
    bad_answer: str | None = None


@dataclass
class EvalSet:
    prompt_id: str
    path: Path
    cases: list[Case]
    schema: type[BaseModel] | None = None
    temperature: float | None = None


@dataclass
class CaseResult:
    prompt_id: str
    case_id: str
    passed: bool
    failures: list[str] = field(default_factory=list)
    answer: Any = None
    model: str = ""
    seconds: float = 0.0


def _import(ref: str) -> Any:
    module, _, name = ref.partition(":")
    if not module or not name:
        raise EvalError(f"{ref!r}: expected 'module:name'")
    return getattr(importlib.import_module(module), name)


def load(path: Path) -> EvalSet:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise EvalError(f"cannot read {path}: {e}") from e
    prompt_id = data.get("prompt")
    if not isinstance(prompt_id, str):
        raise EvalError(f"{path}: 'prompt' is missing")
    prompts.get(prompt_id)  # the prompt must exist
    schema = _import(data["schema"]) if data.get("schema") else None
    cases, seen = [], set()
    for raw in data.get("cases", []):
        case_id = raw.get("id")
        if not case_id or case_id in seen:
            raise EvalError(f"{path}: every case needs a unique 'id' (got {case_id!r})")
        seen.add(case_id)
        checks = raw.get("checks") or []
        if not checks:
            raise EvalError(f"{path} [{case_id}]: a case needs at least one check")
        for check in checks:
            if check.get("type") not in CHECK_TYPES:
                raise EvalError(f"{path} [{case_id}]: unknown check type {check.get('type')!r}")
        if "sample_answer" not in raw:
            raise EvalError(f"{path} [{case_id}]: 'sample_answer' is missing")
        cases.append(Case(case_id, dict(raw.get("vars", {})), checks, raw["sample_answer"], raw.get("bad_answer")))
    if not cases:
        raise EvalError(f"{path}: no cases")
    return EvalSet(prompt_id, path, cases, schema, data.get("temperature"))


def all_sets() -> list[EvalSet]:
    sets = []
    for agent, folder in sorted(prompts._agent_dirs().items()):
        for path in sorted((folder / "evals").glob("*.toml")):
            sets.append(load(path))
    return sets


def parse_answer(text: str, schema: type[BaseModel] | None) -> Any:
    """A JSON answer, validated like the gateway does; plain text stays text."""
    if schema is None:
        return text.strip()
    from core.llm import parse_json

    data = parse_json(text)
    return schema.model_validate(data).model_dump(by_alias=True)


def _pick(answer: Any, check: dict) -> Any:
    name = check.get("field")
    if name is None:
        return answer
    if not isinstance(answer, dict) or name not in answer:
        raise KeyError(name)
    return answer[name]


def _subset(expected: Any, actual: Any) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and _subset(v, actual[k]) for k, v in expected.items())
    return expected == actual


def _as_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def run_check(check: dict, answer: Any, case_vars: dict) -> str | None:
    """None when the check passes, else a short reason."""
    kind = check["type"]
    label = f"{kind}" + (f"[{check['field']}]" if "field" in check else "")
    try:
        value = _pick(answer, check)
    except KeyError as e:
        return f"{label}: the answer has no {e} field"
    text = _as_text(value)
    if kind == "json_fields":
        expected = check["expect"]
        return None if _subset(expected, value) else f"{label}: expected {expected}, got {value}"
    if kind == "contains":
        missing = [v for v in check["values"] if v.lower() not in text.lower()]
        return f"{label}: missing {missing}" if missing else None
    if kind == "not_contains":
        found = [v for v in check["values"] if v.lower() in text.lower()]
        return f"{label}: contains {found}" if found else None
    if kind == "max_chars":
        return f"{label}: {len(text)} characters, limit {check['value']}" if len(text) > check["value"] else None
    if kind == "min_chars":
        return f"{label}: {len(text)} characters, needs {check['value']}" if len(text) < check["value"] else None
    if kind == "matches":
        return None if re.search(check["pattern"], text) else f"{label}: no match for {check['pattern']!r}"
    if kind == "not_matches":
        m = re.search(check["pattern"], text)
        return f"{label}: {m.group(0)!r} matches {check['pattern']!r}" if m else None
    if kind == "equals":
        return None if text.strip().lower() == str(check["value"]).strip().lower() else f"{label}: expected {check['value']!r}, got {text.strip()[:80]!r}"
    if kind == "python":
        reason = _import(check["ref"])(value, case_vars)
        return f"{label}: {reason}" if reason else None
    return f"unknown check {kind!r}"


def check_answer(case: Case, answer: Any) -> list[str]:
    return [reason for check in case.checks if (reason := run_check(check, answer, case.vars))]


def run_offline(eval_set: EvalSet) -> list[CaseResult]:
    """Render each case and run its checks on the sample answer (must pass) and bad answer (must fail)."""
    results = []
    for case in eval_set.cases:
        failures = []
        try:
            prompts.render(eval_set.prompt_id, **case.vars)
        except prompts.PromptError as e:
            failures.append(f"render: {e}")
        try:
            failures += [f"sample answer: {r}" for r in check_answer(case, parse_answer(case.sample_answer, eval_set.schema))]
        except Exception as e:
            failures.append(f"sample answer is invalid: {e}")
        if case.bad_answer is not None:
            try:
                if not check_answer(case, parse_answer(case.bad_answer, eval_set.schema)):
                    failures.append("bad answer passed every check: the checks are too weak")
            except Exception:
                pass  # an answer that doesn't even parse is caught, which is what we want
        results.append(CaseResult(eval_set.prompt_id, case.id, not failures, failures))
    return results


def run_live(eval_set: EvalSet) -> list[CaseResult]:
    """Send every case to the configured LLM and check the real answers."""
    from core import llm

    results = []
    task = f"eval.{eval_set.prompt_id}"
    for case in eval_set.cases:
        started = time.monotonic()
        rendered = prompts.render(eval_set.prompt_id, **case.vars)
        try:
            if eval_set.schema:
                completion = llm.generate(
                    rendered, task=task, temperature=eval_set.temperature,
                    json_mode=True, schema=llm.json_schema(eval_set.schema),
                )
            else:
                completion = llm.generate(rendered, task=task, temperature=eval_set.temperature)
            answer = parse_answer(completion.text, eval_set.schema)
            failures = check_answer(case, answer)
            model = f"{completion.provider}/{completion.model}"
        except Exception as e:
            answer, failures, model = None, [f"no usable answer: {e}"], ""
        results.append(CaseResult(eval_set.prompt_id, case.id, not failures, failures, answer, model, round(time.monotonic() - started, 1)))
    return results


def _save(results: list[CaseResult]) -> Path:
    from core.db import data_dir

    out = data_dir() / "evals"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    rows = [
        {**r.__dict__, "prompt_version": prompts.get(r.prompt_id).version}
        for r in results
    ]
    path.write_text(json.dumps(rows, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m core.evals", description="Run the prompt test sets.")
    parser.add_argument("--live", action="store_true", help="send the cases to the configured LLM (uses API calls)")
    parser.add_argument("--prompt", help="only this prompt, e.g. social.critic")
    args = parser.parse_args(argv)
    if args.live:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")  # API keys, as the bot and the doctor read them

    sets = [s for s in all_sets() if not args.prompt or s.prompt_id == args.prompt]
    if not sets:
        print(f"No test set for {args.prompt!r}." if args.prompt else "No test sets found.")
        return 1
    results: list[CaseResult] = []
    for eval_set in sets:  # print each test set as it finishes: a live run takes a while
        for r in run_live(eval_set) if args.live else run_offline(eval_set):
            results.append(r)
            extra = f"  {r.model} {r.seconds}s" if args.live else ""
            print(f"{'PASS' if r.passed else 'FAIL'}  {r.prompt_id} v{prompts.get(r.prompt_id).version}  {r.case_id}{extra}", flush=True)
            for reason in r.failures:
                print(f"        {reason}", flush=True)
    passed = sum(r.passed for r in results)
    print(f"\n{passed}/{len(results)} cases passed ({'live' if args.live else 'offline'}).")
    covered = {s.prompt_id for s in all_sets()}
    untested = [p.id for p in prompts.all_prompts() if p.id not in covered]
    if untested and not args.prompt:
        print("Prompts without a test set: " + ", ".join(untested))
    if args.live:
        print(f"Saved to {_save(results)}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
