"""Social drafts in the approval inbox.

The Telegram review flow edits a working copy of the draft; every change is saved
here, so a draft survives a restart and can be picked up again with /drafts.
The draft's ID is kept inside the working copy under ``DRAFT_ID``.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from core import drafts

AGENT = "social"
DRAFT_ID = "_draft_id"
REPLY_KIND = "x_reply"
# A drafted reply is only worth sending while the conversation is fresh
REPLY_TTL = timedelta(hours=24)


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


NETWORKS = ("x", "facebook", "instagram")


def normalize_networks(networks: dict[str, bool] | None) -> dict[str, bool]:
    """{x, facebook, instagram} -> succeeded. Older drafts stored one "meta" result for both."""
    networks = dict(networks or {})
    if "meta" in networks:
        meta = bool(networks.pop("meta"))
        networks.setdefault("facebook", meta)
        networks.setdefault("instagram", meta)
    return {n: bool(networks.get(n, True)) for n in NETWORKS}


def _status(networks: dict[str, bool]) -> drafts.Status:
    if all(networks.values()):
        return "published"
    return "failed" if not any(networks.values()) else "partially_published"


def record_publish(draft: dict[str, Any], result: dict[str, Any]) -> None:
    """Store where an approved draft was sent and set its status from the result."""
    if not draft.get(DRAFT_ID):
        return
    networks = normalize_networks(
        result.get("networks") or {"x": result.get("x_success", True), "meta": result.get("meta_success", True)}
    )
    drafts.set_status(
        draft[DRAFT_ID],
        _status(networks),
        via="telegram",
        result={
            "networks": networks,
            "media_path": result.get("image_path", ""),
            "caption": result.get("meta_caption", ""),
            "x_post_text": result.get("x_post_text", ""),
        },
    )


def failed_networks(draft: drafts.Draft) -> list[str]:
    """Networks a published draft still has to reach."""
    networks = normalize_networks((draft.result or {}).get("networks"))
    return [n for n, ok in networks.items() if not ok]


def failed_upload() -> drafts.Draft | None:
    """The latest draft that failed on at least one network, for Retry."""
    return drafts.latest_with_failures(AGENT)


def record_retry(draft_id: str, networks: dict[str, bool]) -> None:
    """After a retry: networks maps each network to whether it has now succeeded."""
    current = drafts.get(draft_id)
    if current is None:
        return
    merged = {**normalize_networks((current.result or {}).get("networks")), **normalize_networks(networks)}
    drafts.set_status(draft_id, _status(merged), via="telegram", result={**(current.result or {}), "networks": merged})


def pending() -> list[drafts.Draft]:
    """Posts waiting for review (reply drafts have their own buttons and are left out)."""
    return [d for d in drafts.list_open(agent=AGENT) if d.kind != REPLY_KIND]


def resume(draft: drafts.Draft) -> dict[str, Any]:
    """Turn a stored draft back into the working copy the review flow uses."""
    return {**draft.payload, DRAFT_ID: draft.id}


# --- replies to mentions on X ----------------------------------------------------

def handled_reply_tweet_ids() -> set[str]:
    """Tweets that already have a reply draft (pending, sent or discarded): never draft twice."""
    return {str(d.payload.get("tweet_id")) for d in drafts.list_by_kind(AGENT, REPLY_KIND)}


def save_replies(replies: list[dict[str, Any]]) -> list[drafts.Draft]:
    """Store drafted replies in the approval inbox, skipping tweets already handled."""
    handled = handled_reply_tweet_ids()
    saved = []
    for reply in replies:
        if str(reply.get("tweet_id")) in handled:
            continue
        saved.append(drafts.create(AGENT, REPLY_KIND, reply, ttl=REPLY_TTL))
        handled.add(str(reply.get("tweet_id")))
    return saved


def open_reply(draft_id: str) -> drafts.Draft | None:
    draft = drafts.get_open(draft_id)
    return draft if draft and draft.kind == REPLY_KIND else None


def record_reply(draft_id: str, sent: bool) -> None:
    drafts.set_status(draft_id, "published" if sent else "failed", via="telegram", result={"sent": sent})


def discard_reply(draft_id: str) -> None:
    if open_reply(draft_id):
        drafts.set_status(draft_id, "rejected", via="telegram")
