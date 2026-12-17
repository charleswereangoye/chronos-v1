"""Chronos's local database: one SQLite file under the data folder.

- Location: $CHRONOS_DATA_DIR/chronos.db, default <repo>/data/chronos.db (git-ignored).
- Uses Python's built-in sqlite3: no extra dependency. WAL mode, so the bot and
  the scheduler can read while the other writes.
- Schema changes are numbered migrations in MIGRATIONS. They run once, in order,
  the first time a connection is opened; the applied version is kept in the
  database. Never edit a migration that has shipped: add a new one.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from collections.abc import Iterator

ROOT = Path(__file__).resolve().parent.parent

MIGRATIONS: list[str] = [
    # 1: drafts awaiting approval, and agent runs
    """
    CREATE TABLE drafts (
        id          TEXT PRIMARY KEY,
        agent       TEXT NOT NULL,
        kind        TEXT NOT NULL,
        status      TEXT NOT NULL,
        payload     TEXT NOT NULL,
        result      TEXT,
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL,
        decided_at  TEXT,
        decided_via TEXT,
        expires_at  TEXT
    );
    CREATE INDEX drafts_by_status ON drafts (agent, kind, status, created_at);

    CREATE TABLE runs (
        id          TEXT PRIMARY KEY,
        agent       TEXT NOT NULL,
        action      TEXT NOT NULL,
        trigger     TEXT NOT NULL,
        status      TEXT NOT NULL,
        input       TEXT,
        output      TEXT,
        error       TEXT,
        started_at  TEXT NOT NULL,
        finished_at TEXT,
        duration_ms INTEGER
    );
    CREATE INDEX runs_by_agent ON runs (agent, started_at);
    """,
    # 2: one row per LLM call, for usage, cost and daily budgets
    """
    CREATE TABLE llm_calls (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        task          TEXT NOT NULL,
        agent         TEXT NOT NULL,
        provider      TEXT NOT NULL,
        model         TEXT NOT NULL,
        ok            INTEGER NOT NULL,
        error         TEXT,
        latency_ms    INTEGER NOT NULL,
        input_chars   INTEGER NOT NULL,
        output_chars  INTEGER NOT NULL,
        input_tokens  INTEGER,
        output_tokens INTEGER,
        created_at    TEXT NOT NULL
    );
    CREATE INDEX llm_calls_by_agent ON llm_calls (agent, created_at);
    """,
    # 3: which prompt file and version made each LLM call (core/prompts.py)
    """
    ALTER TABLE llm_calls ADD COLUMN prompt_id TEXT;
    ALTER TABLE llm_calls ADD COLUMN prompt_version INTEGER;
    CREATE INDEX llm_calls_by_prompt ON llm_calls (prompt_id, prompt_version);
    """,
    # 4: the trade journal: every setup shown as ready, and what happened after
    """
    CREATE TABLE journal (
        id          TEXT PRIMARY KEY,   -- the trade idea's draft id
        symbol      TEXT NOT NULL,
        direction   TEXT NOT NULL,
        strategy    TEXT,
        entry_1     REAL NOT NULL,
        entry_2     REAL,
        stop        REAL NOT NULL,
        target_1    REAL NOT NULL,
        target_2    REAL NOT NULL,
        shown_at    INTEGER NOT NULL,   -- UTC seconds
        expires_at  INTEGER NOT NULL,
        approved    INTEGER NOT NULL DEFAULT 0,  -- the owner took it
        outcome     TEXT NOT NULL DEFAULT 'open',
        r           REAL NOT NULL DEFAULT 0,
        filled      TEXT NOT NULL DEFAULT '[]',
        closed_at   INTEGER
    );
    CREATE INDEX journal_by_outcome ON journal (outcome, shown_at);
    """,
    # 5: the Forex agent was renamed Markets
    """
    UPDATE drafts SET agent = 'markets' WHERE agent = 'forex';
    UPDATE runs SET agent = 'markets' WHERE agent = 'forex';
    UPDATE llm_calls SET agent = 'markets', task = 'markets' || substr(task, 6) WHERE agent = 'forex';
    """,
    # 6: calendar reminders already sent, so none is sent twice
    """
    CREATE TABLE reminders_sent (
        key     TEXT PRIMARY KEY,
        sent_at TEXT NOT NULL
    );
    """,
    # 7: the chat assistant's recent conversation (was agents/general_chat/state/chat_memory.json)
    """
    CREATE TABLE chat_messages (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id    TEXT NOT NULL,
        role       TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
        content    TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX chat_messages_user ON chat_messages (user_id, id);
    """,
]

_migrated: set[Path] = set()
_lock = threading.Lock()


def data_dir() -> Path:
    env = os.getenv("CHRONOS_DATA_DIR", "").strip()
    return Path(env).expanduser() if env else ROOT / "data"


def db_path() -> Path:
    return data_dir() / "chronos.db"


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    for number, sql in enumerate(MIGRATIONS[version:], start=version + 1):
        conn.executescript(f"BEGIN; {sql}; PRAGMA user_version = {number}; COMMIT;")


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """A connection that commits on success and rolls back on error."""
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        with _lock:
            if path not in _migrated:
                _migrate(conn)
                _migrated.add(path)
        with conn:
            yield conn
    finally:
        conn.close()
    try:
        path.chmod(0o600)  # personal data: readable by the owner only
    except OSError:
        pass
