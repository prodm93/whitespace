"""Ideation as durable steps: the selection, a graph search for each selected need, the
groups of entities, the council's first half, then its second half and the save.

Each ``run_ideation`` call of a job has its own identity, made from the job and the call's
position in the tool loop. It names the call's steps, its saved objects and its saved
ideation run, so a later call in the same job keeps the earlier one's run, and a replay of
a call finds its own steps.
"""

from __future__ import annotations

from typing import Any

from _artifacts import bounded_summary, bounded_title_previews, save_artifact
from _budget import SLICE_FLOOR_SECONDS, SLICE_SECONDS, Deadline, run_stage, run_unit
from _community_step import CAP_SECONDS, FLOOR_SECONDS, prepare_groups, saved_exploration
from _ideation_retrieval_step import _ideation_select_action, load_completed, retrieve
from _runtime import get_pipeline
from _stage_state import load_stage, save_stage, stage_exists
from aws_durable_execution_sdk_python import DurableContext


async def _ideation_communities_action(
    job_id: str, call: str, deadline: Deadline
) -> dict[str, Any]:
    """Group the graph once for the ideators, unless the first half is kept."""
    explorer = get_pipeline().ideation_stages.explorer
    if explorer is None or await stage_exists(job_id, "ideated", call=call):
        return {}
    return await prepare_groups(explorer, job_id, "ideation", call, deadline)


async def _ideation_first_action(
    job_id: str, call: str, retrieved: dict[str, Any], deadline: Deadline
) -> dict[str, Any]:
    """Run the council's first half on the saved input and evidence, unless it is kept."""
    if await stage_exists(job_id, "ideated", call=call):
        return {"saved": True}
    value, completed = await load_completed(job_id, call, retrieved)
    stages = get_pipeline().ideation_stages
    exploration = None
    if stages.explorer is not None:
        exploration = await saved_exploration(stages.explorer, job_id, "ideation", call, deadline)
    state = await stages.first(
        list(value.needs),
        value.profile,
        fresh_start=value.fresh_start,
        completed=completed,
        exploration=exploration,
    )
    await save_stage(job_id, "ideated", state, call=call)
    return {"saved": True}


async def _ideation_finish_action(
    job_id: str, call: str, gap_run_id: str, deadline: Deadline
) -> dict[str, Any]:
    state = await load_stage(job_id, "ideated", call=call)
    out = await get_pipeline().ideation_stages.finish(
        state, run_id=f"{job_id}-ideation-{call}", gap_run_id=gap_run_id, job_id=job_id
    )
    proposals = out["proposals"]
    proposal_previews = bounded_title_previews([p["title"] for p in proposals])
    proposals_ref = (
        await save_artifact(job_id, f"proposals-{call}", proposals) if proposals else None
    )
    titles = "; ".join(proposal_previews)
    return {
        "summary": bounded_summary(f"Ideation complete. {len(proposals)} proposals: {titles}"),
        "session_updates": {
            "proposals_ref": proposals_ref,
            "proposal_titles": proposal_previews,
            "proposal_count": len(proposals),
            "blocked_reason": None,
            "ideation_ran": True,
        },
    }


def _first_half(context: DurableContext, job_id: str, call: str, searches: int) -> None:
    """Search for every need, group the graph, then draft; a kept first half ends this early."""
    retrieved = retrieve(context, job_id, call, searches)
    if not retrieved["saved"]:
        run_unit(
            context,
            f"ideation_communities-{call}",
            lambda d: _ideation_communities_action(job_id, call, d),
            floor=FLOOR_SECONDS,
            cap=CAP_SECONDS,
        )
        run_stage(
            context,
            f"ideation_first-{call}",
            lambda d: _ideation_first_action(job_id, call, retrieved, d),
        )


def _handle_ideation(
    session: dict[str, Any],
    context: DurableContext,
    args: dict[str, Any],
    job_id: str,
    fresh_start: bool,
    call: str,
) -> str:
    """Run the ideation steps of the call at position ``call`` (``"<turn>-<index>"``);
    apply their session updates and return the summary. The call's proposal artifact ref is
    appended to those of the job's earlier calls."""
    s_snap, a_snap = dict(session), dict(args)
    selected = run_unit(
        context,
        f"ideation_select-{call}",
        lambda _d: _ideation_select_action(job_id, call, s_snap, a_snap, fresh_start),
        floor=SLICE_FLOOR_SECONDS,
        cap=SLICE_SECONDS,
    )
    action = selected["refused"]
    if action is None:
        if not selected["saved"]:
            _first_half(context, job_id, call, selected["searches"])
        gap_run_id = str(s_snap.get("gap_run_id", ""))
        action = run_stage(
            context,
            f"ideation_finish-{call}",
            lambda d: _ideation_finish_action(job_id, call, gap_run_id, d),
        )
    updates = dict(action["session_updates"])
    ref = updates.pop("proposals_ref", None)
    new_titles = updates.pop("proposal_titles", None)
    new_count = updates.pop("proposal_count", None)
    if ref:
        session["proposals_refs"] = list(session.get("proposals_refs", [])) + [ref]
    if new_titles is not None:
        combined = list(session.get("proposal_titles", [])) + list(new_titles)
        session["proposal_titles"] = bounded_title_previews(combined)
    if new_count is not None:
        session["proposal_count"] = int(session.get("proposal_count", 0)) + int(new_count)
    if "proposals" in updates:
        updates["proposals"] = list(session.get("proposals", [])) + updates["proposals"]
    session.update(updates)
    return str(action["summary"])
