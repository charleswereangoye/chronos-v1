"""The owner's profile: who Chronos works for.

Everything user-specific (contact details, career history, chat persona, which
data sources to read) lives in a TOML file, never in code. Chronos looks for:

1. the path in the CHRONOS_PROFILE environment variable, or
2. config/profile.toml (git-ignored; copy it from config/profile.example.toml).

If neither exists it loads the example profile and logs a warning, so tests and
a first run still work.
"""

from __future__ import annotations

import logging
import os
import tomllib
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PATH = ROOT / "config" / "profile.toml"
EXAMPLE_PATH = ROOT / "config" / "profile.example.toml"

GENERIC_PERSONA = (
    "You are Chronos, a concise, practical AI assistant. "
    "Answer clearly and help the user get things done."
)


class Owner(BaseModel):
    name: str
    email: str = ""
    phone: str = ""
    location: str = ""


class Links(BaseModel):
    portfolio: str = ""
    github: str = ""
    linkedin: str = ""


class Experience(BaseModel):
    role: str
    company: str
    duration: str = ""
    highlights: list[str] = Field(default_factory=list)


class Project(BaseModel):
    name: str
    role: str = ""
    stack: str = ""
    highlights: list[str] = Field(default_factory=list)


class Education(BaseModel):
    degree: str
    institution: str
    location: str = ""
    year: str = ""


class Career(BaseModel):
    title: str = ""
    seniority_level: str = "junior"
    current_status: str = ""
    summary: str = ""
    skills: list[str] = Field(default_factory=list)
    experience: list[Experience] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)


class Chat(BaseModel):
    default_persona: str = "Standard"
    personas: dict[str, str] = Field(default_factory=dict)

    def persona(self, name: str | None = None) -> str:
        key = name or self.default_persona
        return self.personas.get(key) or self.personas.get(self.default_persona) or GENERIC_PERSONA


class Sources(BaseModel):
    # Private repository names and descriptions are sent to the LLM only if enabled.
    github_include_private: bool = False


class Agents(BaseModel):
    # Agent names (from each agents/<folder>/agent.toml) to hide and not run
    disabled: list[str] = Field(default_factory=list)


class Profile(BaseModel):
    owner: Owner
    links: Links = Field(default_factory=Links)
    career: Career = Field(default_factory=Career)
    chat: Chat = Field(default_factory=Chat)
    sources: Sources = Field(default_factory=Sources)
    agents: Agents = Field(default_factory=Agents)
    is_example: bool = False

    def contact(self) -> dict[str, str]:
        """Contact fields in the flat shape the CV and cover-letter templates use."""
        return {
            "name": self.owner.name,
            "email": self.owner.email,
            "phone": self.owner.phone,
            "location": self.owner.location,
            "portfolio": self.links.portfolio,
            "github": self.links.github,
            "linkedin": self.links.linkedin,
        }

    def candidate(self) -> dict[str, Any]:
        """The full candidate profile in the shape the job agents use."""
        return {
            **self.contact(),
            "title": self.career.title,
            "seniority_level": self.career.seniority_level,
            "current_status": self.career.current_status,
            "target_company": "",
            "summary": self.career.summary,
            "skills": list(self.career.skills),
            "experience": [e.model_dump() for e in self.career.experience],
            "projects": [p.model_dump() for p in self.career.projects],
            "education": [e.model_dump() for e in self.career.education],
        }


def _read(path: Path, is_example: bool) -> Profile:
    with path.open("rb") as f:
        data = tomllib.load(f)
    return Profile(**data, is_example=is_example)


def profile_path() -> Path:
    env = os.getenv("CHRONOS_PROFILE", "").strip()
    return Path(env).expanduser() if env else DEFAULT_PATH


@cache
def _load(path_str: str, modified: int | None) -> Profile:
    path = Path(path_str)
    if modified is not None:
        return _read(path, is_example=False)
    logger.warning(
        "No profile at %s; using the example profile. Copy config/profile.example.toml "
        "to config/profile.toml and fill it in (or run: python -m core.setup).",
        path,
    )
    return _read(EXAMPLE_PATH, is_example=True)


def load_profile() -> Profile:
    """The profile, read again whenever the file changes, so switching an agent off in
    the setup page (or by hand) shows in Telegram without a restart."""
    path = profile_path()
    modified = path.stat().st_mtime_ns if path.exists() else None
    return _load(str(path), modified)


load_profile.cache_clear = _load.cache_clear  # type: ignore[attr-defined]
