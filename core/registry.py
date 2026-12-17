"""Agent registry: which agents exist, which are switched on, and whether they can run.

Each agent folder under agents/ describes itself in an ``agent.toml`` file (name,
title, order, status, install groups, Python modules and environment keys it
needs). The registry reads those files only, so listing or checking agents never
imports an agent's heavy dependencies.

To add an agent, create ``agents/<folder>/agent.toml``. To switch one off, list
its name under ``[agents] disabled`` in your profile.
"""

from __future__ import annotations

import importlib.util
import os
import tomllib
from functools import cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from core.profile import load_profile

AGENTS_DIR = Path(__file__).resolve().parent.parent / "agents"


class AgentEnv(BaseModel):
    # Keys the agent can't work without
    required: list[str] = Field(default_factory=list)
    # Keys that unlock extra features: {KEY: "what it enables"}
    optional: dict[str, str] = Field(default_factory=dict)


class AgentManifest(BaseModel):
    name: str
    title: str
    emoji: str = ""
    order: int = 100
    status: Literal["ready", "planned"] = "ready"
    description: str = ""
    install_groups: list[str] = Field(default_factory=list)
    python_modules: list[str] = Field(default_factory=list)
    env: AgentEnv = Field(default_factory=AgentEnv)
    folder: str = ""

    @property
    def label(self) -> str:
        return f"{self.emoji} {self.title}".strip()


class AgentCheck(BaseModel):
    manifest: AgentManifest
    enabled: bool
    missing_modules: list[str] = Field(default_factory=list)
    missing_env: list[str] = Field(default_factory=list)
    missing_optional: dict[str, str] = Field(default_factory=dict)
    configured_optional: list[str] = Field(default_factory=list)

    @property
    def runnable(self) -> bool:
        return (
            self.enabled
            and self.manifest.status == "ready"
            and not self.missing_modules
            and not self.missing_env
        )


@cache
def all_agents() -> tuple[AgentManifest, ...]:
    """Every agent with an agent.toml, in menu order. Cached: manifests don't change at runtime."""
    manifests = []
    for path in sorted(AGENTS_DIR.glob("*/agent.toml")):
        with path.open("rb") as f:
            data = tomllib.load(f)
        manifests.append(AgentManifest(**data, folder=path.parent.name))
    names = [m.name for m in manifests]
    duplicates = {n for n in names if names.count(n) > 1}
    if duplicates:
        raise ValueError(f"Duplicate agent names in agent.toml files: {sorted(duplicates)}")
    return tuple(sorted(manifests, key=lambda m: (m.order, m.name)))


def get(name: str) -> AgentManifest | None:
    return next((m for m in all_agents() if m.name == name), None)


def is_enabled(manifest: AgentManifest) -> bool:
    return manifest.name not in load_profile().agents.disabled


def enabled_agents() -> list[AgentManifest]:
    """Agents shown to the user: everything not switched off in the profile."""
    return [m for m in all_agents() if is_enabled(m)]


def _module_installed(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def check(manifest: AgentManifest) -> AgentCheck:
    return AgentCheck(
        manifest=manifest,
        enabled=is_enabled(manifest),
        missing_modules=[m for m in manifest.python_modules if not _module_installed(m)],
        missing_env=[k for k in manifest.env.required if not os.getenv(k, "").strip()],
        missing_optional={k: v for k, v in manifest.env.optional.items() if not os.getenv(k, "").strip()},
        configured_optional=[k for k in manifest.env.optional if os.getenv(k, "").strip()],
    )


def unknown_disabled_names() -> list[str]:
    """Names in the profile's disabled list that match no agent (likely typos)."""
    known = {m.name for m in all_agents()}
    return [n for n in load_profile().agents.disabled if n not in known]
