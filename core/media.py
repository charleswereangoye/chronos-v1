"""The media library: video templates the clip tool saves and the reel maker uses.

Everything lives under $CHRONOS_DATA_DIR/media/templates/<category>/ (default
data/media/templates/general/). Older locations are still read so existing
templates keep working:

- assets/video_templates/<category>/ (v1 reel templates)
- agents/social_agent/templates/*.mp4 (where the clip tool used to save)
"""

from __future__ import annotations

import random
import re
import shutil
from pathlib import Path

from core.db import data_dir

ROOT = Path(__file__).resolve().parent.parent
LEGACY_DIRS = (ROOT / "assets" / "video_templates", ROOT / "agents" / "social_agent" / "templates")
VIDEO_SUFFIXES = (".mp4", ".mov", ".webm")


def library_dir() -> Path:
    return data_dir() / "media" / "templates"


def _slug(text: str, limit: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return slug[:limit] or "template"


def save_template(source: str | Path, name: str, category: str = "general") -> Path:
    """Copy a video into the library and return its new path."""
    source = Path(source)
    folder = library_dir() / _slug(category)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{_slug(name)}{source.suffix.lower() or '.mp4'}"
    counter = 2
    while target.exists():
        target = folder / f"{_slug(name)}_{counter}{source.suffix.lower() or '.mp4'}"
        counter += 1
    shutil.copy2(source, target)
    return target


def _videos(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_SUFFIXES)


def find_templates(category: str = "general") -> list[Path]:
    """Templates for a category, falling back to general, then any template, then legacy folders."""
    library = library_dir()
    category = _slug(category)
    for folder in (library / category, library / "general"):
        if videos := _videos(folder):
            return videos
    if library.is_dir():
        if videos := [v for sub in sorted(library.iterdir()) for v in _videos(sub)]:
            return videos
    for legacy in LEGACY_DIRS:
        for folder in (legacy / category, legacy / "general", legacy):
            if videos := _videos(folder):
                return videos
    return []


def pick_template(category: str = "general", avoid: set[str] | None = None) -> str:
    """A random template for the category, preferring ones not in ``avoid`` (file names). '' if none."""
    templates = find_templates(category)
    if not templates:
        return ""
    fresh = [t for t in templates if t.name not in (avoid or set())]
    return str(random.choice(fresh or templates))
