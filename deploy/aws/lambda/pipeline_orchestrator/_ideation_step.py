"""Ideation as two durable steps: the council's first half, then its second half and the save.

Each ``run_ideation`` call of a job has its own identity, made from the job and the call's
position in the tool loop. It names the call's two steps, its state object and its saved
ideation run, so a later call in the same job keeps the earlier one's run, and a replay of
a call finds its own steps.
"""

from __future__ import annotations

from typing import Any

from _actions import _ideation_choice
from _artifacts import (
    bounded_summary,
    bounded_title_previews,
    resolve_needs,
    resolve_profile,
    save_artifact,
)
from _budget import Deadline, run_stage
from _runtime import get_pipeline
from _stage_state import load_stage, save_stage, stage_exists
from aws_durable_execution_sdk_python import DurableContext


async def _ideation_first_action(
    job_id: str,
    call: str,
    session_snap: dict[str, Any],
    tool_args: dict[str, Any],
    fresh_start: bool,
    deadline: Deadline,
) -> dict[str, Any]:
    resolved_snap = dict(session_snap)
    if resolved_snap.get("profile") is None and resolved_snap.get("profile_ref"):
        resolved_snap["profile"] = await resolve_profile(job_id, resolved_snap)
    if not resolved_snap.get("needs") and resolved_snap.get("needs_ref"):
        resolved_snap["needs"] = await resolve_needs(job_id, resolved_snap)
    choice = _ideation_choice(resolved_snap, tool_args)
    if choice["refused"] is not None:
        return {"refused": choice["refused"]}
    if await stage_exists(job_id, "ideated", call=call):
        return {"refused": None}
    from whitespace.schemas.gap import UnmetNeed
    from whitespace.schemas.profile import ProfessionalProfile

    state = await get_pipeline().ideation_stages.first(
        [UnmetNeed.model_validate(n) for n in choice["chosen"]],
        ProfessionalProfile.model_validate(choice["profile"]),
        fresh_start=fresh_start,
    )
    await save_stage(job_id, "ideated", state, call=call)
    return {"refused": None}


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


def _handle_ideation(
    session: dict[str, Any],
    context: DurableContext,
    args: dict[str, Any],
    job_id: str,
    fresh_start: bool,
    call: str,
) -> str:
    """Run the two ideation steps of the call at position ``call`` (``"<turn>-<index>"``);
    apply their session updates and return the summary. The call's proposal artifact ref is
    appended to those of the job's earlier calls."""
    s_snap, a_snap = dict(session), dict(args)
    first = run_stage(
        context,
        f"ideation_first-{call}",
        lambda d: _ideation_first_action(job_id, call, s_snap, a_snap, fresh_start, d),
    )
    action = first["refused"]
    if action is None:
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
