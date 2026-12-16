"""LLM provider and routing settings: config/llm.toml, overridden by config/llm.local.toml."""

from __future__ import annotations

import os
import tomllib
from functools import cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

ROOT = Path(__file__).resolve().parent.parent.parent
CONFIG_PATH = ROOT / "config" / "llm.toml"
LOCAL_PATH = ROOT / "config" / "llm.local.toml"


class ProviderConfig(BaseModel):
    type: Literal["gemini", "openai", "anthropic"]
    base_url: str = ""
    api_key_env: str = ""
    model: str = ""
    models: list[str] = Field(default_factory=list)  # gemini: model per key group
    # What the model can take in besides text: "image", "audio" (audio: gemini only).
    # A call with an image or a voice note skips providers that can't take it.
    inputs: list[Literal["text", "image", "audio"]] = Field(default_factory=lambda: ["text"])

    @model_validator(mode="after")
    def _audio_needs_gemini(self) -> "ProviderConfig":
        if "audio" in self.inputs and self.type != "gemini":
            raise ValueError(f"inputs: audio is supported for type 'gemini' only, not {self.type!r}")
        return self

    def accepts(self, kinds: set[str]) -> bool:
        return kinds <= set(self.inputs) | {"text"}


class Routing(BaseModel):
    default: list[str] = Field(default_factory=lambda: ["gemini"])
    tasks: dict[str, list[str]] = Field(default_factory=dict)


class Budget(BaseModel):
    daily_calls_per_agent: int = 1000


class LLMConfig(BaseModel):
    providers: dict[str, ProviderConfig]
    routing: Routing = Field(default_factory=Routing)
    budget: Budget = Field(default_factory=Budget)

    def order_for(self, task: str) -> list[str]:
        """Provider names to try for a task: the most specific task prefix wins."""
        parts = task.split(".")
        for i in range(len(parts), 0, -1):
            key = ".".join(parts[:i])
            if key in self.routing.tasks:
                return self.routing.tasks[key]
        return self.routing.default


def _merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in override.items():
        out[key] = _merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


@cache
def load() -> LLMConfig:
    with CONFIG_PATH.open("rb") as f:
        data = tomllib.load(f)
    local = Path(os.getenv("CHRONOS_LLM_CONFIG", "") or LOCAL_PATH)
    if local.is_file():
        with local.open("rb") as f:
            data = _merge(data, tomllib.load(f))
    return LLMConfig(**data)
