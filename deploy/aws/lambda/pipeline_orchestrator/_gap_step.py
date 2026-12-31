"""The gap analysis as a row of durable steps, with the reservation lifecycle."""

from __future__ import annotations

from typing import Any

from _budget import run_slices, run_stage, run_sync_unit, run_unit
from _community_step import CAP_SECONDS, FLOOR_SECONDS
from _gap_actions import (
    _gap_build_action,
    _gap_dedup_action,
    _gap_embed_action,
    _gap_finish_action,
    _gap_ontology_action,
    _gap_prepare_action,
    _gap_search_action,
    too_many_items,
)
from _gap_identify_actions import (
    _gap_cleanup_action,
    _gap_communities_action,
    _gap_identify_action,
)
from _reservation_ops import _convert_reservation, _release_reservation
from _reservation_state import ReservationMode
from aws_durable_execution_sdk_python import DurableContext

from whitespace.agents._graph_items import GraphBuildError, nothing_added


def _names(results: list[dict[str, Any]]) -> list[str]:
    return [r["name"] for r in results if r.get("name")]


def _run_gap_steps(
    context: DurableContext, session: dict[str, Any], job_id: str, fresh_start: bool
) -> dict[str, Any]:
    """Every gap step in order; returns the ``summary`` and ``session_updates`` of the last.

    When an embed slice of the history failed, search and identify embed nothing and keep
    everything that would have needed those vectors; when one of the findings failed, the
    duplicate filter drops only exact duplicates."""
    s_snap = dict(session)
    prepared = run_stage(
        context, "gap_prepare", lambda d: _gap_prepare_action(job_id, s_snap, fresh_start, d)
    )
    if prepared["blocked"]:
        reason = prepared["blocked"]
        return {"summary": reason, "session_updates": {"blocked_reason": reason}}
    history = run_slices(
        context,
        "gap_embed_history",
        lambda b, d: _gap_embed_action(job_id, "history", "prepared", b, d),
    )
    embed = not any(r.get("failed") for r in history)
    names = _names(history) if embed else []
    run_stage(
        context, "gap_search", lambda d, n=list(names): _gap_search_action(job_id, n, embed, d)
    )
    found = run_slices(
        context,
        "gap_embed_findings",
        lambda b, d: _gap_embed_action(job_id, "findings", "searched", b, d),
    )
    names = names + _names(found)
    semantic = not any(r.get("failed") for r in found)
    dedup = run_slices(
        context,
        "gap_dedup",
        lambda b, d, n=list(names): _gap_dedup_action(job_id, n, semantic, b, d),
    )
    if dedup[-1].get("too_many"):
        raise too_many_items(int(dedup[-1]["too_many"]))
    items, group = int(dedup[-1]["items"]), int(dedup[-1]["group"])
    run_stage(context, "gap_ontology", lambda d: _gap_ontology_action(job_id, d))
    total_processed = 0
    for start in range(0, items, group):
        stop = min(start + group, items)
        built = run_unit(
            context,
            f"gap_build_{start}",
            lambda d, s=start, e=stop: _gap_build_action(job_id, s, e, d),
        )
        total_processed += int(built.get("processed", 0))
        for index in built["pending"]:
            single = run_unit(
                context,
                f"gap_build_{index}_single",
                lambda d, i=index: _gap_build_action(job_id, i, i + 1, d),
            )
            total_processed += int(single.get("processed", 0))
    if items > 0 and total_processed == 0:
        raise GraphBuildError(nothing_added(items))
    cleanup = run_stage(context, "gap_cleanup", lambda d: _gap_cleanup_action(job_id, d))
    if not cleanup["saved"]:
        run_unit(
            context,
            "gap_communities",
            lambda d: _gap_communities_action(job_id, d),
            floor=FLOOR_SECONDS,
            cap=CAP_SECONDS,
        )
    identified = run_stage(
        context, "gap_identify", lambda d, n=list(names): _gap_identify_action(job_id, n, embed, d)
    )
    finish_names = list(names)
    if identified.get("vector_name"):
        finish_names.append(identified["vector_name"])
    return run_stage(
        context, "gap_finish", lambda d, n=finish_names: _gap_finish_action(job_id, n, d)
    )


def _handle_gap_analysis(
    context: DurableContext,
    session: dict[str, Any],
    job_id: str,
    user_id: str,
    fresh_start: bool,
    reservation_mode: ReservationMode | None,
) -> dict[str, Any]:
    """Run gap analysis with reservation lifecycle.

    Mutates *session* in place on success.
    """
    action = _run_gap_steps(context, session, job_id, fresh_start)
    session.update(action["session_updates"])

    if reservation_mode != "required":
        return {"summary": action["summary"], "ran": True, "reservation_done": False}

    if action["session_updates"].get("blocked_reason"):
        run_sync_unit(
            context,
            "release_reservation_blocked",
            lambda uid=user_id, jid=job_id: _release_reservation(uid, jid, "claimed"),
        )
    else:
        run_sync_unit(
            context,
            "convert_reservation",
            lambda uid=user_id, jid=job_id: _convert_reservation(uid, jid),
        )

    return {"summary": action["summary"], "ran": True, "reservation_done": True}
