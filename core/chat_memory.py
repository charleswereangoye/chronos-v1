"""The chat assistant's recent conversation, kept in the database (table chat_messages).

Only text is kept: never a photo or a voice note itself. Each user keeps their last
`keep` messages; older ones are deleted as new ones arrive.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from core import db

logger = logging.getLogger(__name__)

LEGACY_FILE = Path(__file__).resolve().parent.parent / "agents" / "general_chat" / "state" / "chat_memory.json"


def history(user_id: str) -> list[dict[str, str]]:
    """The user's kept messages, oldest first, as {"role", "content"}."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT role, content FROM chat_messages WHERE user_id = ? ORDER BY id", (str(user_id),)
        ).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in rows]


def add(user_id: str, role: str, content: str, keep: int) -> None:
    """Add one message, then drop all but the newest `keep` for this user."""
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO chat_messages (user_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            (str(user_id), role, content, db.now()),
        )
        conn.execute(
            "DELETE FROM chat_messages WHERE user_id = ? AND id NOT IN "
            "(SELECT id FROM chat_messages WHERE user_id = ? ORDER BY id DESC LIMIT ?)",
            (str(user_id), str(user_id), keep),
        )


def clear(user_id: str | None = None) -> int:
    """Forget one user's conversation, or everyone's. Returns how many messages went."""
    with db.connect() as conn:
        if user_id is None:
            return conn.execute("DELETE FROM chat_messages").rowcount
        return conn.execute("DELETE FROM chat_messages WHERE user_id = ?", (str(user_id),)).rowcount


def count() -> int:
    with db.connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0]


def import_legacy(path: Path | None = None) -> int:
    """Copy the old chat_memory.json into the database once, then delete the file.

    Leaves the file alone (and imports nothing) if it can't be read, so nothing is lost."""
    path = path or LEGACY_FILE
    if not path.exists():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
        rows = [(str(uid), m["role"], m["content"]) for uid, messages in data.items() for m in messages
                if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)]
    except (ValueError, AttributeError, KeyError, TypeError) as e:
        logger.warning("Couldn't read %s (%s); left it where it is", path, e)
        return 0
    with db.connect() as conn:
        conn.executemany(
            "INSERT INTO chat_messages (user_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            [(*r, db.now()) for r in rows],
        )
    path.unlink()
    logger.info("Moved %d chat messages from %s into the database", len(rows), path.name)
    return len(rows)
