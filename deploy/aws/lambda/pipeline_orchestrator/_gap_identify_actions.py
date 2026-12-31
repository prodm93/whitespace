"""From a built graph to the identifiers' candidates: clean it, group it, let them explore."""

from __future__ import annotations

from typing import Any

import _stage_state
from _budget import Deadline
from _community_step import prepare_groups, saved_exploration
from _runtime import get_pipeline
from _stage_state import save_stage


async def _gap_cleanup_action(job_id: str, deadline: Deadline) -> dict[str, Any]:
    """Remove what repeated build steps left twice; ``saved`` says the candidates are kept."""
    if await _stage_state.stage_exists(job_id, "identified"):
        return {"saved": True}
    if not await _stage_state.stage_exists(job_id, "cleaned"):
        await get_pipeline().gap_stages.clean(await _stage_state.load_stage(job_id, "ontology"))
        await save_stage(job_id, "cleaned", {})
    return {"saved": False}


async def _gap_communities_action(job_id: str, deadline: Deadline) -> dict[str, Any]:
    explorer = get_pipeline().gap_stages.explorer
    if explorer is None or await _stage_state.stage_exists(job_id, "identified"):
        return {}
    return await prepare_groups(explorer, job_id, "gap", "gap", deadline)


async def _gap_identify_action(
    job_id: str, vector_names: list[str], embed_misses: bool, deadline: Deadline
) -> dict[str, Any]:
    if await _stage_state.stage_exists(job_id, "identified"):
        existing = await _stage_state.load_stage(job_id, "identified")
        return {"vector_name": existing.get("_identify_vector_name")}
    state = await _stage_state.load_stage(job_id, "ontology")
    cleaned = await _stage_state.stage_exists(job_id, "cleaned")
    cache = await _stage_state.load_cache(job_id, vector_names)
    stages = get_pipeline().gap_stages
    exploration = None
    if stages.explorer is not None:
        exploration = await saved_exploration(stages.explorer, job_id, "gap", "gap", deadline)
    identified = await stages.identify(
        state, cache, embed_misses=embed_misses, cleaned=cleaned, exploration=exploration
    )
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
