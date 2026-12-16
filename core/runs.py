"""Run records: every agent action that ran, when, how long, and how it ended.

Use ``record`` around the work::

    async with runs.record("markets", "scan", trigger="schedule", input={"pair": pair}) as run:
        result = await do_scan()
        run.output = {"trade_action": result.trade_action}

A run that raises is stored as ``failed`` with the error, and the error is
re-raised. A body can mark a handled failure with ``run.fail("reason")``.
"""

from __future__ import annotations

import json
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Literal
from collections.abc import AsyncIterator

from core.db import connect, now

Trigger = Literal["telegram", "schedule", "web", "test"]


@dataclass
class RunHandle:
    id: str
    output: dict[str, Any] | None = None
    error: str | None = None
    _failed: bool = field(default=False, repr=False)

    def fail(self, reason: str) -> None:
        self._failed = True
        self.error = reason


@asynccontextmanager
async def record(
    agent: str, action: str, *, trigger: Trigger, input: dict[str, Any] | None = None
) -> AsyncIterator[RunHandle]:
    run = RunHandle(id=uuid.uuid4().hex[:12])
    started = time.monotonic()
    with connect() as conn:
        conn.execute(
            "INSERT INTO runs (id, agent, action, trigger, status, input, started_at) VALUES (?, ?, ?, ?, 'running', ?, ?)",
            (run.id, agent, action, trigger, json.dumps(input or {}, default=str), now()),
        )
    status = "succeeded"
    try:
        yield run
        if run._failed:
            status = "failed"
    except Exception as exc:
        status, run.error = "failed", f"{type(exc).__name__}: {exc}"
        raise
    finally:
        with connect() as conn:
            conn.execute(
                "UPDATE runs SET status = ?, output = ?, error = ?, finished_at = ?, duration_ms = ? WHERE id = ?",
                (
                    status,
                    json.dumps(run.output, default=str) if run.output is not None else None,
                    run.error,
                    now(),
                    int((time.monotonic() - started) * 1000),
                    run.id,
                ),
            )


def recent(agent: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
    query = "SELECT * FROM runs"
    args: list[Any] = []
    if agent:
        query += " WHERE agent = ?"
        args.append(agent)
    with connect() as conn:
        rows = conn.execute(query + " ORDER BY started_at DESC, rowid DESC LIMIT ?", [*args, limit]).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["input"] = json.loads(d["input"]) if d["input"] else None
        d["output"] = json.loads(d["output"]) if d["output"] else None
        out.append(d)
    return out
