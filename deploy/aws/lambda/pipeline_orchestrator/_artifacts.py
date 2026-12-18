"""Checkpoint-bucket artifact helpers that keep durable step payloads bounded."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from typing import Any

import _stage_state

_MAX_INLINE_RESULT_BYTES = 64_000
_MAX_SUMMARY_BYTES = 8_000
_MAX_PREVIEW_LIST_BYTES = 4_096
_MAX_PREVIEW_ITEM_BYTES = 256
_MAX_REASON_BYTES = 4_000


def truncate_utf8(text: str, max_bytes: int, suffix: str = "...") -> str:
    """Truncate ``text`` cleanly on a UTF-8 code-point boundary within ``max_bytes``."""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    suffix_bytes = suffix.encode("utf-8")
    budget = max(0, max_bytes - len(suffix_bytes))
    head = raw[:budget].decode("utf-8", errors="ignore")
    return f"{head}{suffix}"


def bounded_summary(text: str) -> str:
    """Keep tool summary strings compact by UTF-8 bytes for durable step returns."""
    return truncate_utf8(text, _MAX_SUMMARY_BYTES)


def bounded_title_previews(
    titles: list[str],
    *,
    max_total_bytes: int = _MAX_PREVIEW_LIST_BYTES,
    max_item_bytes: int = _MAX_PREVIEW_ITEM_BYTES,
) -> list[str]:
    """Return a UTF-8 byte-bounded preview list of titles for router status messages."""
    previews: list[str] = []
    used = 2
    reserve_tail = 32
    total = len(titles)
    for idx, title in enumerate(titles):
        item = truncate_utf8(str(title), max_item_bytes)
        cost = len(json.dumps(item, ensure_ascii=False).encode("utf-8")) + 2
        remaining_after = total - idx - 1
        tail_allowance = reserve_tail if remaining_after > 0 else 0
        if previews and used + cost + tail_allowance > max_total_bytes:
            previews.append(f"... (+{total - idx} more)")
            break
        if not previews and used + cost > max_total_bytes:
            previews.append(truncate_utf8(item, max(16, max_total_bytes - reserve_tail - 8)))
            if remaining_after > 0:
                previews.append(f"... (+{remaining_after} more)")
            break
        previews.append(item)
        used += cost
    return previews


def _artifact_name(name: str, data: Any) -> str:
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()[:16]
    return f"artifact-{name}-{digest}.json"


async def save_artifact(job_id: str, name: str, data: Any) -> str:
    """Write an immutable JSON artifact in the checkpoints bucket and return its name."""
    obj_name = _artifact_name(name, data)
    await _stage_state._put(job_id, obj_name, data)
    return obj_name


async def load_artifact(job_id: str, name: str) -> Any:
    """Load an artifact from the checkpoints bucket for the open tenant run."""
    return await _stage_state._get(job_id, name)


def load_artifact_sync(job_id: str, name: str, *, owner: str) -> Any:
    """Synchronously load an artifact for ``owner`` without requiring ``open_run``."""
    bucket = os.environ["CHECKPOINTS_BUCKET"]
    key = f"stage-state/{owner}/{job_id}/{name}"
    return _stage_state._get_sync(bucket, key)


async def resolve_domain(job_id: str, session: dict[str, Any]) -> str:
    """Read a saved domain inside the preparation step, after any explicit override."""
    ref = session.get("domain_ref")
    if ref:
        domain: str = await load_artifact(job_id, ref)
        return domain
    return str(session.get("domain", ""))


async def resolve_profile(job_id: str, session_snap: dict[str, Any]) -> dict[str, Any] | None:
    """Return the session's profile dict from inline state or its checkpoint artifact."""
    inline = session_snap.get("profile")
    if inline is not None:
        return dict(inline)
    ref = session_snap.get("profile_ref")
    if ref:
        loaded: dict[str, Any] = await load_artifact(job_id, str(ref))
        return loaded
    return None


async def resolve_needs(job_id: str, session_snap: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the session's needs list from inline state or its checkpoint artifact."""
    inline = session_snap.get("needs")
    if inline:
        return list(inline)
    ref = session_snap.get("needs_ref")
    if ref:
        loaded: list[dict[str, Any]] = await load_artifact(job_id, str(ref))
        return loaded
    return []


def publish_and_bound(
    job_id: str,
    owner: str,
    session: dict[str, Any],
    meta: dict[str, Any],
    publish_fn: Callable[[str, dict[str, Any]], None],
) -> dict[str, Any]:
    """Hydrate full results from checkpoint artifacts, publish to S3, and return a bounded value."""
    needs_rehydrated = bool(session.get("needs_rehydrated", False))
    if needs_rehydrated:
        needs: list[dict[str, Any]] = []
    elif session.get("needs_ref"):
        needs = list(load_artifact_sync(job_id, str(session["needs_ref"]), owner=owner))
    else:
        needs = list(meta.get("needs", []))

    proposals: list[dict[str, Any]] = list(meta.get("proposals", []))
    for ref in session.get("proposals_refs", []):
        proposals.extend(load_artifact_sync(job_id, str(ref), owner=owner))

    full_result: dict[str, Any] = {
        "needs": needs,
        "proposals": proposals,
        "status": meta["status"],
        "reason": meta["reason"],
    }
    if meta["status"] == "awaiting_selection":
        full_result["gap_run_id"] = session["gap_run_id"]
    publish_fn(job_id, full_result)

    encoded = json.dumps(full_result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) <= _MAX_INLINE_RESULT_BYTES:
        return full_result
    reason = meta["reason"]
    bounded_reason = truncate_utf8(reason, _MAX_REASON_BYTES) if isinstance(reason, str) else reason
    return {
        "status": meta["status"],
        "reason": bounded_reason,
        "result_key": f"results/{job_id}.json",
        "needs_count": len(needs),
        "proposals_count": len(proposals),
    }
