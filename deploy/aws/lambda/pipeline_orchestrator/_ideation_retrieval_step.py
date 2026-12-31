"""The steps of an ideation call before its council: fix the input, then search for each need."""

from __future__ import annotations

from typing import Any

from _actions import _ideation_choice
from _artifacts import resolve_needs, resolve_profile
from _budget import run_slices
from _deadline import MAX_SLICES, Deadline, NoProgressError
from _ideation_progress import CallInput, load_progress_of, save_input
from _runtime import get_pipeline
from _stage_state import stage_exists
from aws_durable_execution_sdk_python import DurableContext

from whitespace.agents._ideation_evidence import (
    CompletedRetrieval,
    EvidenceSoFar,
    nothing_searched,
    verify,
)
from whitespace.retrieval_errors import CheckpointIntegrityError
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.profile import ProfessionalProfile

# Kept back from a slice's search time, so that a stopped search and its save still fit.
_SEARCH_RESERVE_SECONDS = 5.0


async def _ideation_select_action(
    job_id: str,
    call: str,
    session_snap: dict[str, Any],
    tool_args: dict[str, Any],
    fresh_start: bool,
) -> dict[str, Any]:
    """The refusal, or the number of searches to make for the needs the user confirmed.

    ``saved`` says that the council's first half of this call is already kept.
    """
    snap = dict(session_snap)
    if snap.get("profile") is None and snap.get("profile_ref"):
        snap["profile"] = await resolve_profile(job_id, snap)
    if not snap.get("needs") and snap.get("needs_ref"):
        snap["needs"] = await resolve_needs(job_id, snap)
    choice = _ideation_choice(snap, tool_args)
    if choice["refused"] is not None:
        return {"refused": choice["refused"]}
    if await stage_exists(job_id, "ideated", call=call):
        return {"refused": None, "saved": True}
    needs = [UnmetNeed.model_validate(need) for need in choice["chosen"]]
    profile = ProfessionalProfile.model_validate(choice["profile"])
    plan = get_pipeline().ideation_stages.retrieval.prepare(needs, profile)
    kept = await save_input(job_id, call, needs, profile, plan, fresh_start=fresh_start)
    return {"refused": None, "saved": False, "searches": len(kept.plan.briefs)}


async def _ideation_retrieve_action(
    job_id: str, call: str, before: dict[str, Any] | None, deadline: Deadline
) -> dict[str, Any]:
    """Search for the next needs; ``range`` names the saved evidence up to ``next``."""
    start, last = (before["next"], before["range"]) if before is not None else (0, None)
    if await stage_exists(job_id, "ideated", call=call):
        return {"done": True, "saved": True, "next": start, "range": last}
    progress = await load_progress_of(job_id, call)
    plan = progress.input.plan
    evidence = nothing_searched(plan)
    if last is not None:
        evidence = _verified(progress.input, await progress.committed(last), start)
    if evidence.done:
        after = await progress.commit(evidence.next, evidence)
    else:
        after = await get_pipeline().ideation_stages.retrieval.search_batch(
            plan,
            evidence,
            progress,
            lambda: max(0.0, deadline.work() - _SEARCH_RESERVE_SECONDS),
        )
    moved = after.done or after.next > start
    return {
        "done": after.done,
        "saved": False,
        "next": after.next,
        "range": start if moved else last,
    }


def _verified(value: CallInput, evidence: EvidenceSoFar | None, end: int) -> EvidenceSoFar:
    if evidence is None or verify(value.plan, evidence).next != end:
        raise CheckpointIntegrityError(
            "The saved search progress for this run is damaged or incomplete."
        )
    return evidence


def retrieve(context: DurableContext, job_id: str, call: str, searches: int) -> dict[str, Any]:
    """Run the search slices of a call to their end and return the last one's result."""
    from whitespace.agents._ideation_retrieval import RetrievalLimits

    most = MAX_SLICES * RetrievalLimits().batch
    if searches > most:
        raise NoProgressError(
            f"The selected gaps need {searches} searches; the limit is {most}. "
            "Select fewer gaps and start again."
        )
    return run_slices(
        context,
        f"ideation_retrieve-{call}",
        lambda before, deadline: _ideation_retrieve_action(job_id, call, before, deadline),
    )[-1]


async def load_completed(
    job_id: str, call: str, retrieved: dict[str, Any]
) -> tuple[CallInput, CompletedRetrieval]:
    """The input of the call and the evidence that its last slice committed."""
    progress = await load_progress_of(job_id, call)
    evidence = _verified(
        progress.input, await progress.committed(retrieved["range"]), retrieved["next"]
    )
    return progress.input, CompletedRetrieval(progress.input.plan, evidence)
