"""Replay-safe completion of the gap council's second half inside a vector cache."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from whitespace.orchestration._gap_council_state import load_mid_state
from whitespace.orchestration._run_records import apply_gap_completion
from whitespace.orchestration.gap_council_graph import GapCouncilGraph
from whitespace.store.base import SessionStore
from whitespace.tools._vector_cache import VectorCache
from whitespace.tools.dedup import SemanticDeduplicator


async def finish_gap_stage(
    council: GapCouncilGraph,
    store: SessionStore | None,
    dedup: SemanticDeduplicator,
    state: dict[str, Any],
    cache: VectorCache | None = None,
) -> dict[str, Any]:
    """Run the gap council's second half inside ``cache`` and persist the result.

    Persists one immutable completion outcome before writing discards or run rows, so an
    interrupted persistence step replays the committed outcome without re-running synthesis.
    """
    mid = load_mid_state(state)
    run_id = mid["run_id"]
    domain = mid["domain"].strip().lower()
    if store is not None:
        completed = await store.get_run_completion(run_id, "gap")
        if completed is not None:
            await apply_gap_completion(store, completed)
            return {"needs": completed["needs"], "run_id": run_id, "domain": completed["domain"]}
        saved = await store.get_gap_run(run_id)
        if saved is not None:
            return {
                "needs": [n.model_dump(mode="json") for n in saved.needs],
                "run_id": saved.run_id,
                "domain": (saved.domain or domain).strip().lower(),
            }
        if await store.is_empty_run(run_id, "gap"):
            return {"needs": [], "run_id": run_id, "domain": domain}
    with dedup.cached(VectorCache() if cache is None else cache):
        needs, discards = await council.run_second_half(mid)
    profile = mid["profile"]
    outcome: dict[str, Any] = {
        "run_id": run_id,
        "domain": domain,
        "timestamp": datetime.now(UTC).isoformat(),
        "needs": [n.model_dump(mode="json") for n in needs],
        "discards": list(discards),
        "keep_findings": mid["keep_findings"],
        "profile": None if profile is None else profile.model_dump(mode="json"),
    }
    if store is not None:
        outcome = await store.save_run_completion(run_id, "gap", outcome)
        await apply_gap_completion(store, outcome)
    return {"needs": outcome["needs"], "run_id": run_id, "domain": outcome["domain"]}
