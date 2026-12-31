"""The duplicate filter of the gap analysis, one slice at a time."""

from __future__ import annotations

import logging
from typing import Any

from whitespace.orchestration._gap_council_state import dump_mid_state, load_mid_state
from whitespace.orchestration._gap_dedup_slice import scan_slice
from whitespace.orchestration._research_stage import ResearchStage, format_findings
from whitespace.schemas.research import RawFinding
from whitespace.tools._dedup_slices import Clock
from whitespace.tools._vector_cache import VectorCache
from whitespace.tools.dedup import SemanticDeduplicator, dedup_texts

logger = logging.getLogger(__name__)


async def dedup_gap_stage(
    research: ResearchStage,
    dedup: SemanticDeduplicator,
    state: dict[str, Any],
    progress: dict[str, Any] | None,
    cache: VectorCache | None,
    *,
    seconds: float,
    semantic: bool,
    clock: Clock,
    group_size: int,
) -> dict[str, Any]:
    """One slice from ``progress`` on; the last one returns the state for the next stage."""
    mid = load_mid_state({k: v for k, v in state.items() if k != "new_findings"})
    new = [RawFinding.model_validate(f) for f in state["new_findings"]]
    pool = mid["run_memory"].prior_findings + new
    unique, texts = dedup_texts(pool)
    if len(pool) >= 2 and semantic:
        kept, end = await scan_slice(dedup, texts, progress, cache, seconds=seconds, clock=clock)
    else:
        kept, end = list(range(len(unique))), len(unique)
    if end < len(unique):
        return {"progress": {"kept": kept, "next": end}, "done": False, "state": None}
    findings = [unique[index] for index in kept] if len(pool) >= 2 else pool
    logger.info("GapStages: %d findings -> %d after dedup", len(pool), len(findings))
    await research.store_new(mid["run_id"], findings, new, keep_findings=mid["keep_findings"])
    done = dump_mid_state({**mid, "findings": findings, "findings_text": format_findings(findings)})
    working = {k: v for k, v in done.items() if k not in ("embed_texts",)}
    items = len(mid["doc_paths"]) + len(findings)
    return {
        "progress": {"kept": kept, "next": end},
        "done": True,
        "state": {**working, "items": items},
        "items": items,
        "group": max(1, group_size),
    }
