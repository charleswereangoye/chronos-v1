"""Prompts as versioned files.

Each prompt lives next to its agent, in agents/<folder>/prompts/<name>.toml:

    version = 1
    description = "What the prompt is for"
    system = "Optional system instruction"
    template = '''
    Text with {{ placeholders }}.
    '''

A prompt is named "<agent>.<name>", for example "social.critic" (the agent name
comes from its agent.toml). ``render("social.critic", quote=...)`` fills it in.
Every placeholder must be given and every value given must be used, so a typo
fails loudly instead of sending a broken prompt. Templates have no logic:
the code works out the values, the file holds the words.

The version must go up whenever the text changes. config/prompts.lock.json keeps
a fingerprint of each version; a test fails if a prompt changed without a new
version. After editing a prompt, bump its version and run:

    python -m core.prompts lock

Each LLM call logs the prompt name and version (llm_calls table), so answers
from two versions of a prompt can be compared.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tomllib
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK_FILE = ROOT / "config" / "prompts.lock.json"
PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


class PromptError(Exception):
    """A prompt file is missing or invalid, or was rendered with the wrong values."""


class RenderedPrompt(str):
    """The filled-in prompt text. It is a str, so it can go anywhere a prompt string goes,
    and it carries the prompt's name, version and system instruction for the LLM gateway."""

    prompt_id: str
    version: int
    system: str | None

    def __new__(cls, text: str, prompt_id: str, version: int, system: str | None) -> RenderedPrompt:
        obj = super().__new__(cls, text)
        obj.prompt_id, obj.version, obj.system = prompt_id, version, system
        return obj


@dataclass(frozen=True)
class Prompt:
    id: str
    version: int
    description: str
    template: str
    system: str | None
    path: Path
    variables: frozenset[str] = field(default_factory=frozenset)

    def fingerprint(self) -> str:
        body = json.dumps({"system": self.system, "template": self.template}, sort_keys=True)
        return hashlib.sha256(body.encode()).hexdigest()

    def render(self, **values: object) -> RenderedPrompt:
        missing = self.variables - values.keys()
        unused = values.keys() - self.variables
        if missing or unused:
            parts = []
            if missing:
                parts.append(f"missing {sorted(missing)}")
            if unused:
                parts.append(f"not in the template {sorted(unused)}")
            raise PromptError(f"{self.id} v{self.version}: " + ", ".join(parts))
        text = PLACEHOLDER.sub(lambda m: str(values[m.group(1)]), self.template)
        return RenderedPrompt(text, self.id, self.version, self.system)


def _agent_dirs() -> dict[str, Path]:
    from core import registry

    return {m.name: ROOT / "agents" / m.folder for m in registry.all_agents()}


def _parse(prompt_id: str, path: Path) -> Prompt:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise PromptError(f"{prompt_id}: cannot read {path}: {e}") from e
    version, template = data.get("version"), data.get("template")
    if not isinstance(version, int) or version < 1:
        raise PromptError(f"{prompt_id}: 'version' must be a whole number from 1 ({path})")
    if not isinstance(template, str) or not template.strip():
        raise PromptError(f"{prompt_id}: 'template' is missing or empty ({path})")
    unknown = set(data) - {"version", "description", "system", "template"}
    if unknown:
        raise PromptError(f"{prompt_id}: unknown keys {sorted(unknown)} ({path})")
    system = data.get("system") or None
    if system is not None and PLACEHOLDER.search(system):
        raise PromptError(f"{prompt_id}: 'system' cannot have placeholders ({path})")
    return Prompt(
        id=prompt_id,
        version=version,
        description=str(data.get("description", "")),
        template=template.strip("\n"),
        system=system.strip() if system else None,
        path=path,
        variables=frozenset(PLACEHOLDER.findall(template)),
    )


@cache
def get(prompt_id: str) -> Prompt:
    agent, _, name = prompt_id.partition(".")
    folder = _agent_dirs().get(agent)
    if not folder or not name:
        raise PromptError(f"Unknown prompt {prompt_id!r}: expected '<agent>.<name>'")
    path = folder / "prompts" / f"{name}.toml"
    if not path.is_file():
        raise PromptError(f"Prompt {prompt_id!r} not found: {path.relative_to(ROOT)}")
    return _parse(prompt_id, path)


def render(prompt_id: str, **values: object) -> RenderedPrompt:
    return get(prompt_id).render(**values)


def all_prompts() -> list[Prompt]:
    found = []
    for agent, folder in sorted(_agent_dirs().items()):
        for path in sorted((folder / "prompts").glob("*.toml")):
            found.append(get(f"{agent}.{path.stem}"))
    return found


def read_lock() -> dict[str, dict]:
    if not LOCK_FILE.is_file():
        return {}
    return json.loads(LOCK_FILE.read_text(encoding="utf-8"))


def lock_problems() -> list[str]:
    """Prompts whose text changed without a new version, or that are missing from the lock."""
    lock, problems = read_lock(), []
    for p in all_prompts():
        entry = lock.get(p.id)
        if entry is None:
            problems.append(f"{p.id}: not in the lock file (run: python -m core.prompts lock)")
        elif entry["fingerprint"] != p.fingerprint():
            if entry["version"] == p.version:
                problems.append(f"{p.id}: text changed but version is still {p.version}; bump it, then run: python -m core.prompts lock")
            else:
                problems.append(f"{p.id}: version {p.version} is not locked (run: python -m core.prompts lock)")
        elif entry["version"] != p.version:
            problems.append(f"{p.id}: version changed to {p.version} but the text did not; undo it, or run: python -m core.prompts lock")
    stale = lock.keys() - {p.id for p in all_prompts()}
    problems += [f"{name}: in the lock file but the prompt no longer exists (run: python -m core.prompts lock)" for name in sorted(stale)]
    return problems


def write_lock() -> list[str]:
    """Record every prompt's current version. Refuses a changed prompt whose version was not bumped."""
    lock = read_lock()
    refused = []
    new: dict[str, dict] = {}
    for p in all_prompts():
        entry = lock.get(p.id)
        if entry and entry["fingerprint"] != p.fingerprint() and entry["version"] >= p.version:
            refused.append(f"{p.id}: text changed; set version above {entry['version']} first")
            new[p.id] = entry
            continue
        new[p.id] = {"version": p.version, "fingerprint": p.fingerprint()}
    LOCK_FILE.write_text(json.dumps(new, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return refused


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m core.prompts", description="List, check and lock prompt versions.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="every prompt, its version and placeholders")
    sub.add_parser("check", help="fail if a prompt changed without a new version")
    sub.add_parser("lock", help="record the current versions in config/prompts.lock.json")
    args = parser.parse_args(argv)

    if args.command == "list":
        for p in all_prompts():
            print(f"{p.id:32} v{p.version:<3} {', '.join(sorted(p.variables)) or '-'}")
        return 0
    if args.command == "check":
        problems = lock_problems()
        for line in problems:
            print(line)
        print("Prompt lock OK." if not problems else f"{len(problems)} problem(s).")
        return 1 if problems else 0
    refused = write_lock()
    for line in refused:
        print(line)
    print(f"Locked {len(all_prompts()) - len(refused)} prompt(s)." + (f" Refused {len(refused)}." if refused else ""))
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
