"""The approval inbox: anything an agent wants to send out waits here for the owner.

A draft is created as ``pending``. The owner approves, edits or rejects it from a
client (Telegram today). Drafts are stored in the database, so they survive a
restart; short-lived ones (trade ideas) carry an expiry time.

Statuses:
    pending              waiting for the owner
    approved             accepted (nothing to send, e.g. a logged trade idea)
    published            sent everywhere it was meant to go
    partially_published  sent to some destinations; ``result`` says which failed
    failed               approved, but sending failed everywhere
    rejected             dismissed, cancelled or replaced by a regenerated draft
    expired              no longer valid
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel

from core.db import connect, now

Status = Literal["pending", "approved", "published", "partially_published", "failed", "rejected", "expired"]
OPEN = ("pending",)


class Draft(BaseModel):
    id: str
    agent: str
    kind: str
    status: Status
    payload: dict[str, Any]
    result: dict[str, Any] | None = None
    created_at: str
    updated_at: str
    decided_at: str | None = None
    decided_via: str | None = None
    expires_at: str | None = None

    @property
    def is_expired(self) -> bool:
        return bool(self.expires_at) and datetime.fromisoformat(self.expires_at) <= datetime.now(UTC)


def _row(row) -> Draft | None:
    if row is None:
        return None
    data = dict(row)
    data["payload"] = json.loads(data["payload"])
    data["result"] = json.loads(data["result"]) if data["result"] else None
    return Draft(**data)


def create(agent: str, kind: str, payload: dict[str, Any], ttl: timedelta | None = None) -> Draft:
    draft_id = uuid.uuid4().hex[:8]  # short: it travels in Telegram button data
    stamp = now()
    expires = (datetime.now(UTC) + ttl).isoformat(timespec="seconds") if ttl else None
    with connect() as conn:
        conn.execute(
            "INSERT INTO drafts (id, agent, kind, status, payload, created_at, updated_at, expires_at)"
            " VALUES (?, ?, ?, 'pending', ?, ?, ?, ?)",
            (draft_id, agent, kind, json.dumps(payload, default=str), stamp, stamp, expires),
        )
    return get(draft_id)  # type: ignore[return-value]


def get(draft_id: str) -> Draft | None:
    with connect() as conn:
        return _row(conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone())


def get_open(draft_id: str) -> Draft | None:
    """The draft if it is still pending and not expired; marks it expired if it ran out."""
    draft = get(draft_id)
    if draft is None or draft.status not in OPEN:
        return None
    if draft.is_expired:
        set_status(draft_id, "expired")
        return None
    return draft


def update_payload(draft_id: str, payload: dict[str, Any]) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE drafts SET payload = ?, updated_at = ? WHERE id = ?",
            (json.dumps(payload, default=str), now(), draft_id),
        )


def set_status(
    draft_id: str,
    status: Status,
    *,
    via: str | None = None,
    result: dict[str, Any] | None = None,
) -> None:
    stamp = now()
    decided = stamp if status != "pending" else None
    with connect() as conn:
        conn.execute(
            "UPDATE drafts SET status = ?, updated_at = ?, decided_at = COALESCE(?, decided_at),"
            " decided_via = COALESCE(?, decided_via), result = COALESCE(?, result) WHERE id = ?",
            (status, stamp, decided, via, json.dumps(result, default=str) if result is not None else None, draft_id),
        )


def list_open(agent: str | None = None, kind: str | None = None) -> list[Draft]:
    """Pending, unexpired drafts, newest first. Expired ones are marked as such."""
    query = "SELECT * FROM drafts WHERE status = 'pending'"
    args: list[Any] = []
    if agent:
        query += " AND agent = ?"
        args.append(agent)
    if kind:
        query += " AND kind = ?"
        args.append(kind)
    with connect() as conn:
        rows = [_row(r) for r in conn.execute(query + " ORDER BY created_at DESC, rowid DESC", args)]
    open_drafts = []
    for d in rows:
        if d is None:
            continue
        if d.is_expired:
            set_status(d.id, "expired")
        else:
            open_drafts.append(d)
    return open_drafts


def list_by_kind(agent: str, kind: str, limit: int = 500) -> list[Draft]:
    """Recent drafts of one kind, any status, newest first."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM drafts WHERE agent = ? AND kind = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (agent, kind, limit),
        ).fetchall()
    return [d for d in (_row(r) for r in rows) if d is not None]


def latest_with_failures(agent: str) -> Draft | None:
    """Most recent draft that was published to some destinations but not all."""
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM drafts WHERE agent = ? AND status IN ('partially_published', 'failed')"
            " ORDER BY updated_at DESC, rowid DESC LIMIT 1",
            (agent,),
        ).fetchone()
    return _row(row)
