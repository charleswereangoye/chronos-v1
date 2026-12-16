"""Social drafts in the approval inbox.

The Telegram review flow edits a working copy of the draft; every change is saved
here, so a draft survives a restart and can be picked up again with /drafts.
The draft's ID is kept inside the working copy under ``DRAFT_ID``.
"""

from __future__ import annotations

from typing import Any

from core import drafts

AGENT = "social"
DRAFT_ID = "_draft_id"


def _payload(draft: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in draft.items() if k != DRAFT_ID}


def save(draft: dict[str, Any], replaces: dict[str, Any] | None = None) -> dict[str, Any]:
    """Store a newly generated draft. A draft it replaces (regenerate) is marked rejected."""
    if replaces and replaces.get(DRAFT_ID) and drafts.get_open(replaces[DRAFT_ID]):
        drafts.set_status(replaces[DRAFT_ID], "rejected", via="telegram")
    stored = drafts.create(AGENT, str(draft.get("type", "post")), _payload(draft))
    return {**draft, DRAFT_ID: stored.id}


def update(draft: dict[str, Any]) -> None:
    """Save edits made during review."""
    if draft.get(DRAFT_ID):
        drafts.update_payload(draft[DRAFT_ID], _payload(draft))


def cancel(draft: dict[str, Any] | None) -> None:
    if draft and draft.get(DRAFT_ID) and drafts.get_open(draft[DRAFT_ID]):
        drafts.set_status(draft[DRAFT_ID], "rejected", via="telegram")


def record_publish(draft: dict[str, Any], result: dict[str, Any]) -> None:
    """Store where an approved draft was sent and set its status from the result."""
    if not draft.get(DRAFT_ID):
        return
    networks = {"x": bool(result.get("x_success", True)), "meta": bool(result.get("meta_success", True))}
    status = "published" if all(networks.values()) else ("failed" if not any(networks.values()) else "partially_published")
    drafts.set_status(
        draft[DRAFT_ID],
        status,
        via="telegram",
        result={
            "networks": networks,
            "media_path": result.get("image_path", ""),
            "caption": result.get("meta_caption", ""),
            "x_post_text": result.get("x_post_text", ""),
        },
    )


def failed_upload() -> drafts.Draft | None:
    """The latest draft that failed on at least one network, for Retry."""
    return drafts.latest_with_failures(AGENT)


def record_retry(draft_id: str, networks: dict[str, bool]) -> None:
    """After a retry, networks maps each network to whether it has now succeeded."""
    current = drafts.get(draft_id)
    if current is None:
        return
    result = {**(current.result or {}), "networks": networks}
    status = "published" if all(networks.values()) else "partially_published"
    drafts.set_status(draft_id, status, via="telegram", result=result)


def pending() -> list[drafts.Draft]:
    return drafts.list_open(agent=AGENT)


def resume(draft: drafts.Draft) -> dict[str, Any]:
    """Turn a stored draft back into the working copy the review flow uses."""
    return {**draft.payload, DRAFT_ID: draft.id}
