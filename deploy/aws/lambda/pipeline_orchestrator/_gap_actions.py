"""Prepare, checkpoint and finish one gap analysis across durable steps."""

from __future__ import annotations

from typing import Any

import _stage_state
from _artifacts import (
    bounded_summary,
    bounded_title_previews,
    resolve_domain,
    resolve_profile,
    save_artifact,
)
from _budget import Deadline
from _runtime import current_owner, get_pipeline
from _stage_state import save_stage
from _uploads import localise_paths, upload_keys

MAX_ITEMS = 8000


class TooManyItemsError(Exception):
    """The graph build would need more steps than one execution may hold."""


def too_many_items(items: int) -> TooManyItemsError:
    return TooManyItemsError(
        f"This run has {items} documents and findings for the knowledge graph; the limit is "
        f"{MAX_ITEMS}. Use fewer documents, or start fresh from the gap results to leave out "
        "the findings of earlier runs."
    )


async def _gap_prepare_action(
    job_id: str, session_snap: dict[str, Any], fresh_start: bool, deadline: Deadline
) -> dict[str, Any]:
    profile_dict = await resolve_profile(job_id, session_snap)
    if profile_dict is None:
        return {"blocked": "Cannot run: no profile. Call extract_profile first."}
    domain = await resolve_domain(job_id, session_snap)
    if not domain:
        return {"blocked": "Cannot run: no domain. Call stage(domain=...) first."}
    if await _stage_state.stage_exists(job_id, "prepared"):
        return {"blocked": None}
    from whitespace.schemas.profile import ProfessionalProfile

    keys = upload_keys(session_snap)
    manifest = session_snap.get("upload_manifest") or {}
    local = await localise_paths(keys, current_owner(), manifest=manifest)
    state = await get_pipeline().gap_stages.prepare(
        ProfessionalProfile.model_validate(profile_dict),
        domain,
        local,
        keep_findings=bool(session_snap.get("keep_findings", False)),
        run_id=job_id,
        fresh_start=fresh_start,
    )
    await save_stage(
        job_id, "prepared", {**state, "upload_keys": keys, "upload_manifest": manifest}
    )
    return {"blocked": None}


async def _gap_embed_action(
    job_id: str, phase: str, source: str, before: dict[str, Any] | None, deadline: Deadline
) -> dict[str, Any]:
    cursor = int(before["next"]) if before else 0
    slice_id = deadline.step_name or f"embed-{phase}-{cursor}"
    if await _stage_state.slice_exists(job_id, slice_id):
        return await _stage_state.load_slice(job_id, slice_id)
    state = await _stage_state.load_stage(job_id, source)
    out = await get_pipeline().gap_stages.embed(state, cursor, seconds=deadline.work())
    name = await _stage_state.save_vectors(job_id, phase, cursor, out["next"], out["vectors"])
    decision: dict[str, Any] = {
        "done": out["done"],
        "next": out["next"],
        "name": name,
        "failed": out["failed"],
    }
    if not await _stage_state.save_slice(job_id, slice_id, decision):
        return await _stage_state.load_slice(job_id, slice_id)
    return decision


async def _gap_search_action(
    job_id: str, vector_names: list[str], embed_misses: bool, deadline: Deadline
) -> dict[str, Any]:
    if await _stage_state.stage_exists(job_id, "searched"):
        return {}
    state = await _stage_state.load_stage(job_id, "prepared")
    cache = await _stage_state.load_cache(job_id, vector_names)
    searched = await get_pipeline().gap_stages.search(state, cache, embed_misses=embed_misses)
    await save_stage(job_id, "searched", searched)
    return {}


def _dedup_result_from_state(state: dict[str, Any]) -> dict[str, Any]:
    items = int(state["items"])
    following = int(state.get("_dedup_next", items))
    if items > MAX_ITEMS:
        return {"done": True, "next": following, "name": None, "too_many": items}
    return {
        "done": True,
        "next": following,
        "name": None,
        "items": items,
        "group": int(state.get("_dedup_group", 1)),
    }


async def _gap_dedup_action(
    job_id: str,
    vector_names: list[str],
    semantic: bool,
    before: dict[str, Any] | None,
    deadline: Deadline,
) -> dict[str, Any]:
    if await _stage_state.stage_exists(job_id, "deduped"):
        return _dedup_result_from_state(await _stage_state.load_stage(job_id, "deduped"))
    state = await _stage_state.load_stage(job_id, "searched")
    progress = await _stage_state.load_progress(job_id, before["name"]) if before else None
    cache = await _stage_state.load_cache(job_id, vector_names)
    out = await get_pipeline().gap_stages.dedup(
        state, progress, cache, seconds=deadline.work(), semantic=semantic
    )
    start = int(progress["next"]) if progress else 0
    following = int(out["progress"]["next"])
    if not out["done"]:
        name = await _stage_state.save_progress(job_id, start, following, out["progress"])
        return {"done": False, "next": following, "name": name}
    if out["items"] > MAX_ITEMS:
        return {"done": True, "next": following, "name": None, "too_many": out["items"]}
    deduped = {**out["state"], "_dedup_next": following, "_dedup_group": out["group"]}
    if not await save_stage(job_id, "deduped", deduped):
        return _dedup_result_from_state(await _stage_state.load_stage(job_id, "deduped"))
    return {
        "done": True,
        "next": following,
        "name": None,
        "items": out["items"],
        "group": out["group"],
    }


async def _gap_ontology_action(job_id: str, deadline: Deadline) -> dict[str, Any]:
    if await _stage_state.stage_exists(job_id, "ontology"):
        return {}
    state = await _stage_state.load_stage(job_id, "deduped")
    await localise_paths(
        state["upload_keys"], current_owner(), manifest=state.get("upload_manifest") or {}
    )
    await save_stage(job_id, "ontology", await get_pipeline().gap_stages.ontology(state))
    return {}


async def _gap_build_action(
    job_id: str, start: int, stop: int, deadline: Deadline
) -> dict[str, Any]:
    state = await _stage_state.load_stage(job_id, "ontology")
    await localise_paths(
        state["upload_keys"], current_owner(), manifest=state.get("upload_manifest") or {}
    )
    return await get_pipeline().gap_stages.build(state, start, stop, seconds=deadline.work())


async def _gap_identify_action(
    job_id: str, vector_names: list[str], embed_misses: bool, deadline: Deadline
) -> dict[str, Any]:
    if await _stage_state.stage_exists(job_id, "identified"):
        existing = await _stage_state.load_stage(job_id, "identified")
        return {"vector_name": existing.get("_identify_vector_name")}
    state = await _stage_state.load_stage(job_id, "ontology")
    cache = await _stage_state.load_cache(job_id, vector_names)
    identified = await get_pipeline().gap_stages.identify(state, cache, embed_misses=embed_misses)
    added = cache.added()
    vector_name = (
        await _stage_state.save_named_vectors(job_id, "identify", added) if added else None
    )
    to_save = (
        {**identified, "_identify_vector_name": vector_name}
        if vector_name is not None
        else identified
    )
    if not await save_stage(job_id, "identified", to_save):
        existing = await _stage_state.load_stage(job_id, "identified")
        return {"vector_name": existing.get("_identify_vector_name")}
    return {"vector_name": vector_name}


async def _gap_finish_action(
    job_id: str, vector_names: list[str], deadline: Deadline
) -> dict[str, Any]:
    state = await _stage_state.load_stage(job_id, "identified")
    cache = await _stage_state.load_cache(job_id, vector_names)
    out = await get_pipeline().gap_stages.finish(state, cache)
    needs = out["needs"]
    need_previews = bounded_title_previews([n["title"] for n in needs])
    needs_ref = await save_artifact(job_id, "gap-needs", needs) if needs else None
    titles = "; ".join(need_previews)
    return {
        "summary": bounded_summary(f"Gap analysis complete. {len(needs)} gaps found: {titles}"),
        "session_updates": {
            "need_titles": need_previews,
            "needs_count": len(needs),
            "needs_ref": needs_ref,
            "needs": [],
            "gap_run_id": job_id,
            "blocked_reason": None,
            "needs_rehydrated": False,
            "gap_analysis_ran": True,
        },
    }
