"""Where Chronos keeps login sessions: data/secrets/, readable only by the owner.

Cookies from a logged-in browser session are as good as a password, so they live in one
folder (mode 700, files 600) instead of next to the agents' code. data/ is git-ignored and,
in Docker, mounted from the host.

    from core import secrets
    secrets.path("x_cookies")          # data/secrets/x_cookies.json

Files from before this folder existed are moved here once by `migrate_legacy()`, which the
bot and Chronos Settings call when they start.
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
SECRETS_DIR = ROOT / "data" / "secrets"

# name -> (file in SECRETS_DIR, where it used to be)
FILES = {
    "x_cookies": ("x_cookies.json", ROOT / "agents" / "social_agent" / "state" / "state.json"),
    "linkedin_cookies": ("linkedin_cookies.json", ROOT / "agents" / "job_seeking" / "state" / "linkedin_state.json"),
}


def _dir() -> Path:
    SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(SECRETS_DIR, 0o700)
    return SECRETS_DIR


def path(name: str) -> Path:
    """The file for one secret (it may not exist yet). Fixes its permissions if they're too open."""
    file_name, _ = FILES[name]
    target = SECRETS_DIR / file_name
    if target.exists() and stat.S_IMODE(target.stat().st_mode) & 0o077:
        os.chmod(target, 0o600)
        logger.warning("%s was readable by other users; it's now readable only by you", target)
    return target


def write(name: str, data: bytes) -> Path:
    """Save a secret file: written beside the target, set to 600, then moved into place."""
    target = _dir() / FILES[name][0]
    tmp = target.with_name(f".{target.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, target)
    return target


def remove(name: str) -> bool:
    try:
        path(name).unlink()
        return True
    except FileNotFoundError:
        return False


def migrate_legacy() -> list[str]:
    """Move session files from their old places into data/secrets. Returns what moved."""
    moved = []
    for name, (file_name, old) in FILES.items():
        if not old.exists():
            continue
        target = SECRETS_DIR / file_name
        if target.exists():
            logger.warning("Both %s and %s exist; using the one in %s. Delete the old one.", old, target, SECRETS_DIR)
            continue
        _dir()
        os.chmod(old, 0o600)
        os.replace(old, target)
        moved.append(name)
        logger.info("Moved %s to %s (readable only by you)", old.name, target)
    return moved
