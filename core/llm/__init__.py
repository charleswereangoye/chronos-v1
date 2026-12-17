"""One entry point for every LLM call in Chronos.

    from core import llm
    text = llm.generate("Summarise ...", system="You are ...").text
    data = llm.generate_json("Return JSON with ...")

- Providers come from config/llm.toml (Gemini first by default). Each task can
  have its own order; unconfigured providers are skipped; on an error the next
  one is tried.
- Each call is tagged with a task, "<agent>.<module>", worked out from the
  calling module (e.g. "social.creator_agent"), or passed explicitly.
- Every attempt is logged to the llm_calls table (provider, model, latency,
  size, tokens when the API reports them, error) and counts towards the
  agent's daily budget.
"""

from __future__ import annotations

import json
import logging
import sys
import time
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ValidationError

from core.db import connect, now
from core.llm import config as llm_config
from core.llm.providers import Completion, GeminiProvider, Media, ProviderError, Request, Turn, build  # noqa: F401  (Media, Turn: for callers)

logger = logging.getLogger(__name__)

__all__ = ["BudgetExceeded", "Completion", "NoProvider", "LLMError", "generate", "generate_json", "usage_today"]


class LLMError(RuntimeError):
    """Every configured provider failed."""


class NoProvider(LLMError):
    """No provider is configured for this task (no API keys or models set)."""


class BudgetExceeded(LLMError):
    """The agent reached its daily LLM call limit."""


def _agent_folders() -> dict[str, str]:
    from core import registry

    return {m.folder: m.name for m in registry.all_agents()}


def infer_task(depth: int = 2) -> str:
    """'<agent>.<module>' for the code that called into the LLM layer."""
    frame = sys._getframe(depth)
    while frame and frame.f_globals.get("__name__", "").startswith(("core.llm", "shared.llm")):
        frame = frame.f_back
    module = frame.f_globals.get("__name__", "unknown") if frame else "unknown"
    parts = module.split(".")
    if len(parts) >= 3 and parts[0] == "agents":
        return f"{_agent_folders().get(parts[1], parts[1])}.{parts[-1]}"
    return module


def _log(task: str, provider: str, model: str, ok: bool, error: str | None, started: float, prompt: str, completion: Completion | None) -> None:
    try:
        with connect() as conn:
            conn.execute(
                "INSERT INTO llm_calls (task, agent, provider, model, ok, error, latency_ms, input_chars, output_chars,"
                " input_tokens, output_tokens, created_at, prompt_id, prompt_version)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    task, task.split(".")[0], provider, model, int(ok), (error or "")[:500] or None,
                    int((time.monotonic() - started) * 1000), len(prompt),
                    len(completion.text) if completion else 0,
                    completion.input_tokens if completion else None,
                    completion.output_tokens if completion else None,
                    now(),
                    getattr(prompt, "prompt_id", None),
                    getattr(prompt, "version", None),
                ),
            )
    except Exception as e:  # logging must never break the call
        logger.warning("Could not log LLM call: %s", e)


def usage_today(agent: str | None = None) -> dict[str, int]:
    """Calls made today (UTC) per agent."""
    day = datetime.now(UTC).date().isoformat()
    query = "SELECT agent, COUNT(*) FROM llm_calls WHERE created_at >= ?"
    args: list[Any] = [day]
    if agent:
        query += " AND agent = ?"
        args.append(agent)
    with connect() as conn:
        return {row[0]: row[1] for row in conn.execute(query + " GROUP BY agent", args)}


def generate(
    prompt: str,
    *,
    task: str | None = None,
    system: str | None = None,
    temperature: float | None = None,
    json_mode: bool = False,
    schema: dict | None = None,
    attempts: int = 3,
    history: list[Turn] | None = None,
    media: list[Media] | None = None,
) -> Completion:
    """Text from the first provider that answers. Raises LLMError if none does.

    ``prompt`` may be a plain string or a prompt rendered from a file (core.prompts):
    then its system instruction is used unless ``system`` is given, and its name and
    version are logged with the call."""
    task = task or infer_task()
    if system is None:
        system = getattr(prompt, "system", None)
    agent = task.split(".")[0]
    cfg = llm_config.load()

    limit = cfg.budget.daily_calls_per_agent
    if limit and usage_today(agent).get(agent, 0) >= limit:
        raise BudgetExceeded(f"{agent} reached its daily limit of {limit} LLM calls (config/llm.toml [budget])")

    req = Request(
        prompt=str(prompt), system=system, temperature=temperature, json_mode=json_mode, schema=schema,
        history=list(history or []), media=list(media or []),
    )
    kinds = req.input_kinds()
    errors: list[str] = []
    tried = False
    skipped_for_input: list[str] = []
    for name in cfg.order_for(task):
        pc = cfg.providers.get(name)
        if pc is None:
            continue
        if not pc.accepts(kinds):
            skipped_for_input.append(name)
            continue
        provider = build(name, pc)
        if not provider.available():
            continue
        tried = True
        started = time.monotonic()
        model = pc.model or (pc.models[0] if pc.models else "")
        try:
            completion = provider.complete(req, attempts=attempts) if isinstance(provider, GeminiProvider) else provider.complete(req)
        except ProviderError as e:
            _log(task, name, model, False, str(e), started, prompt, None)
            errors.append(f"{name}: {e}")
            logger.warning("LLM provider %s failed for %s: %s", name, task, e)
            continue
        _log(task, name, completion.model, True, None, started, prompt, completion)
        return completion

    if not tried and skipped_for_input and kinds != {"text"}:
        needed = ", ".join(sorted(kinds - {"text"}))
        raise NoProvider(
            f"No available provider takes {needed} input for {task}: set up Gemini (GEMINI_API_KEY), or add"
            f" {needed!r} to an available provider's inputs in config/llm.toml."
        )
    if not tried:
        raise NoProvider(f"No LLM provider configured for {task}. Set GEMINI_API_KEY (or another provider) in .env.")
    raise LLMError(f"All LLM providers failed for {task}: " + " | ".join(errors))


def parse_json(text: str) -> Any:
    """JSON from a model answer, tolerating code fences and text around it."""
    clean = text.strip()
    if clean.startswith("```"):
        clean = clean.split("\n", 1)[1] if "\n" in clean else clean[3:]
        clean = clean.rsplit("```", 1)[0]
    clean = clean.strip()
    try:
        return json.loads(clean)
    except json.JSONDecodeError:
        for start, end in (("{", "}"), ("[", "]")):
            a, b = clean.find(start), clean.rfind(end)
            if a != -1 and b > a:
                return json.loads(clean[a : b + 1])
        raise


def json_schema(model: type[BaseModel]) -> dict:
    """A self-contained JSON Schema for a Pydantic model (nested models inlined, no $refs)."""
    schema = model.model_json_schema(by_alias=True)
    defs = schema.pop("$defs", {})

    def inline(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return inline(defs[node["$ref"].rsplit("/", 1)[-1]])
            return {k: inline(v) for k, v in node.items()}
        if isinstance(node, list):
            return [inline(v) for v in node]
        return node

    return inline(schema)


def generate_json(prompt: str, *, task: str | None = None, schema: type[BaseModel] | None = None, **kwargs: Any) -> Any:
    """A JSON answer. With ``schema`` (a Pydantic model) the model is told the exact shape, and the
    answer is validated: the result is a dict in that shape, and a mismatch raises ValueError."""
    completion = generate(
        prompt, task=task or infer_task(), json_mode=True, schema=json_schema(schema) if schema else None, **kwargs
    )
    data = parse_json(completion.text)
    if schema is None:
        return data
    try:
        return schema.model_validate(data).model_dump(by_alias=True)
    except ValidationError as e:
        raise ValueError(f"Answer doesn't match {schema.__name__}: {e.error_count()} problem(s): {e.errors()[0]['msg']}") from e
