"""Pipeline action steps for the SaaS durable orchestrator.

Each public function is called from inside a durable step; the caller runs it on the
kept event loop with ``run()``. The pipeline and the store are those of the open run.
Every function either reads/writes external state (pipeline, store, S3) or computes
the status and result shape. Session state is returned as a dict and applied by the
handler body.
"""

from __future__ import annotations

from typing import Any

import _stage_state
from _artifacts import (
    bounded_summary,
    load_artifact,
    save_artifact,
    truncate_utf8,
)
from _budget import Deadline
from _decisions import selection_ids
from _runtime import current_owner, get_pipeline, get_store
from _uploads import localise_paths

from whitespace.agents._selection import SelectionRefusal, choose_needs, requested_titles


async def _rehydrate(payload: dict[str, Any]) -> dict[str, Any]:
    """Return the latest persisted gap run for request-2 session priming.

    The run's stored profile is returned, except when the request stages new profile
    documents: then the profile is ``None`` and the new documents are extracted.
    """
    gap_run = await get_store().get_latest_gap_run()
    if gap_run is None:
        return {"profile": None, "domain": "", "needs": [], "gap_run_id": ""}
    stored = gap_run.profile
    if stored is None or payload.get("profile_paths"):
        profile = None
    else:
        profile = stored.model_dump(mode="json")
    return {
        "profile": profile,
        "domain": gap_run.domain or "",
        "needs": [n.model_dump() for n in gap_run.needs],
        "gap_run_id": gap_run.run_id,
    }


async def _extract_profile_action(
    session_snap: dict[str, Any],
    job_id: str = "",
    before: dict[str, Any] | None = None,
    deadline: Deadline | None = None,
) -> dict[str, Any]:
    paths = session_snap.get("profile_paths", [])
    if not paths:
        msg = "No profile paths staged. Upload profile documents first."
        return {"done": True, "next": 0, "summary": msg, "session_updates": {"blocked_reason": msg}}
    cursor = int(before["next"]) if before else 0
    slice_id = (deadline.step_name if deadline else "") or f"extract-profile-{cursor}"
    if job_id and await _stage_state.slice_exists(job_id, slice_id):
        return await _stage_state.load_slice(job_id, slice_id)
    manifest = session_snap.get("upload_manifest")
    if manifest:
        local_paths = await localise_paths(paths, current_owner(), manifest=manifest)
    else:
        local_paths = await localise_paths(paths, current_owner())
    pipeline = get_pipeline()
    slice_fn = getattr(pipeline, "extract_profile_slice", None)
    if callable(slice_fn):
        from whitespace.schemas.profile import ProfessionalProfile

        prev_ref = before.get("profile_ref") if before else None
        partial = (
            ProfessionalProfile.model_validate(await load_artifact(job_id, str(prev_ref)))
            if prev_ref
            else None
        )
        out = await slice_fn(
            local_paths,
            start_batch=cursor,
            seconds=deadline.work() if deadline is not None else None,
            partial=partial,
        )
        profile_dict = out["profile"]
        done = bool(out["done"])
        next_cursor = int(out["next"])
        if not done and next_cursor == cursor:
            profile_ref = prev_ref
        else:
            profile_ref = (
                await save_artifact(job_id, f"profile-{next_cursor}", profile_dict)
                if profile_dict is not None
                else None
            )
    else:
        profile = await pipeline.extract_profile(local_paths)
        profile_dict = profile.model_dump(mode="json")
        profile_ref = await save_artifact(job_id, "profile", profile_dict)
        done = True
        next_cursor = 1
    decision: dict[str, Any] = {"done": done, "next": next_cursor, "profile_ref": profile_ref}
    if done and profile_dict is not None:
        summary = bounded_summary(
            f"Profile extracted: {len(profile_dict.get('hard_skills', []))} hard skills, "
            f"{len(profile_dict.get('domain_knowledge', []))} domain areas."
        )
        decision["summary"] = summary
        decision["session_updates"] = {
            "has_profile": True,
            "profile_ref": profile_ref,
            "profile": None,
            "blocked_reason": None,
        }
    if job_id and not await _stage_state.save_slice(job_id, slice_id, decision):
        return await _stage_state.load_slice(job_id, slice_id)
    return decision


def _ideation_choice(session_snap: dict[str, Any], tool_args: dict[str, Any]) -> dict[str, Any]:
    """The needs the user confirmed for ideation, or the refusal with its reason.

    Returns ``{"refused": {"summary", "session_updates"}}`` or ``{"refused": None,
    "chosen": [need dicts], "profile": profile dict}``.
    """
    confirmed = session_snap.get("user_selected_titles", [])
    ids = selection_ids(confirmed)
    profile_dict = session_snap.get("profile")
    chosen = choose_needs(
        confirmed,
        {ids.get(t, t) for t in requested_titles(tool_args)},
        session_snap.get("needs", []),
        title=lambda need: need.get("title"),
        has_profile=profile_dict is not None,
    )
    if isinstance(chosen, SelectionRefusal):
        return _refused(chosen.reason, blocked=chosen.blocked)
    return {"refused": None, "chosen": chosen, "profile": profile_dict}


def _refused(summary: str, *, blocked: bool = False) -> dict[str, Any]:
    bounded = bounded_summary(summary)
    updates = {"blocked_reason": bounded} if blocked else {}
    return {"refused": {"summary": bounded, "session_updates": updates}}


_MAX_QUERY_ANSWER_BYTES = 32_000


async def _query_action(question: str) -> str:
    if not question:
        return "No question given."
    answer = await get_pipeline().query(question)
    return truncate_utf8(answer, _MAX_QUERY_ANSWER_BYTES)
