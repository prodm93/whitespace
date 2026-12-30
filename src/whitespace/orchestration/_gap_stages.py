"""The gap analysis as stages that take and return JSON, so each can be one saved step.

prepare; embed (slices); search; embed (slices); dedup (slices); ontology; build (units);
identify; finish. No stage changes the state it was given: each returns a new one.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from whitespace.error_report import error_place
from whitespace.orchestration._gap_council_state import (
    GapCouncilState,
    build_initial_gap_state,
    dump_mid_state,
    load_mid_state,
)
from whitespace.orchestration._gap_dedup_slice import scan_slice
from whitespace.orchestration._gap_history import assemble_gap_memory, history_texts, read_history
from whitespace.orchestration._gap_stage_finish import finish_gap_stage
from whitespace.orchestration._research_stage import RunMemory, format_findings
from whitespace.orchestration.gap_council_graph import GapCouncilGraph
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.schemas.research import RawFinding
from whitespace.store.base import SessionStore
from whitespace.tools._dedup_slices import Clock, embed_slice
from whitespace.tools._vector_cache import VectorCache
from whitespace.tools.dedup import SemanticDeduplicator, dedup_texts

logger = logging.getLogger(__name__)

_EMPTY_HISTORY: dict[str, list[Any]] = {"gap_runs": [], "discards": [], "findings": []}


class GapStages:
    """The stages of one gap analysis, over the gap council, the store and the deduplicator."""

    def __init__(
        self,
        council: GapCouncilGraph,
        store: SessionStore | None,
        deduplicator: SemanticDeduplicator,
        clock: Clock = time.monotonic,
        group_size: int = 0,
    ) -> None:
        self._clock = clock
        self._group_size = group_size
        self._council = council
        self._research = council.research
        self._store = store
        self._dedup = deduplicator

    async def prepare(
        self,
        profile: ProfessionalProfile,
        domain: str,
        doc_paths: list[str],
        *,
        keep_findings: bool,
        run_id: str,
        fresh_start: bool,
    ) -> dict[str, Any]:
        """The run's settings and its history, with the history texts to embed."""
        if fresh_start or self._store is None:
            history: dict[str, Any] = dict(_EMPTY_HISTORY)
        else:
            history = await read_history(self._store)
        initial = build_initial_gap_state(
            profile,
            domain,
            doc_paths,
            keep_findings=keep_findings,
            run_id=run_id,
            run_memory=RunMemory(),
            questions_enabled=False,
        )
        state = dump_mid_state(initial)
        return {**state, "history": history, "embed_texts": history_texts(history, domain)}

    async def embed(self, state: dict[str, Any], start: int, *, seconds: float) -> dict[str, Any]:
        """One slice of embeddings over ``state["embed_texts"]`` from ``start``."""
        texts: list[str] = state["embed_texts"]
        try:
            end, vectors = await embed_slice(
                self._dedup.embedder, texts, start, seconds=seconds, clock=self._clock
            )
        except Exception as error:
            logger.warning("GapStages: no embeddings; next stages keep all: %s", error_place(error))
            return {"next": start, "done": True, "vectors": {}, "failed": True}
        return {"next": end, "done": end >= len(texts), "vectors": vectors, "failed": False}

    async def search(
        self, state: dict[str, Any], cache: VectorCache | None, *, embed_misses: bool = True
    ) -> dict[str, Any]:
        """The run memory, the queries and the new findings; the history is dropped. With
        ``embed_misses=False`` (the history's embedding failed) nothing is embedded."""
        with self._dedup.cached(cache, embed_misses=embed_misses):
            memory = await assemble_gap_memory(
                state["history"], state["domain"], self._dedup, score_neighbours=embed_misses
            )
        working = {k: v for k, v in state.items() if k not in ("history", "embed_texts")}
        mid = load_mid_state({**working, "run_memory": memory.to_dict()})
        queries = await self._council.craft_queries(mid)
        new = await self._research.search(
            queries, domain=state["domain"], prior_queries=memory.prior_queries
        )
        _, texts = dedup_texts(memory.prior_findings + new)
        return {
            **dump_mid_state({**mid, "queries": queries}),
            "new_findings": [f.model_dump(mode="json") for f in new],
            "embed_texts": texts,
        }

    async def dedup(
        self,
        state: dict[str, Any],
        progress: dict[str, Any] | None,
        cache: VectorCache | None,
        *,
        seconds: float,
        semantic: bool = True,
    ) -> dict[str, Any]:
        """One slice of the duplicate filter (``scan_slice``); the last one stores the new
        findings. With ``semantic=False`` (the findings' embedding failed) only exact
        duplicates are dropped."""
        mid = load_mid_state({k: v for k, v in state.items() if k != "new_findings"})
        new = [RawFinding.model_validate(f) for f in state["new_findings"]]
        pool = mid["run_memory"].prior_findings + new
        unique, texts = dedup_texts(pool)
        if len(pool) >= 2 and semantic:
            kept, end = await scan_slice(
                self._dedup, texts, progress, cache, seconds=seconds, clock=self._clock
            )
        else:
            kept, end = list(range(len(unique))), len(unique)
        if end < len(unique):
            return {"progress": {"kept": kept, "next": end}, "done": False, "state": None}
        findings = [unique[index] for index in kept] if len(pool) >= 2 else pool
        logger.info("GapStages: %d findings -> %d after dedup", len(pool), len(findings))
        await self._research.store_new(
            mid["run_id"], findings, new, keep_findings=mid["keep_findings"]
        )
        done = dump_mid_state(
            {**mid, "findings": findings, "findings_text": format_findings(findings)}
        )
        working = {k: v for k, v in done.items() if k not in ("embed_texts",)}
        items = len(mid["doc_paths"]) + len(findings)
        return {
            "progress": {"kept": kept, "next": end},
            "done": True,
            "state": {**working, "items": items},
            "items": items,
            "group": max(1, self._group_size),
        }

    async def ontology(self, state: dict[str, Any]) -> dict[str, Any]:
        mid = load_mid_state(state)
        ontology = await self._research.infer_ontology(mid["doc_paths"], mid["findings"])
        return {**state, "ontology": ontology.model_dump(mode="json")}

    def item_names(self, state: dict[str, Any]) -> list[str]:
        mid = load_mid_state(state)
        return self._research.item_names(mid["doc_paths"], mid["findings"])

    async def build(
        self, state: dict[str, Any], start: int, stop: int, *, seconds: float | None
    ) -> dict[str, Any]:
        mid = load_mid_state(state)
        result = await self._research.ingest(
            mid["doc_paths"],
            mid["findings"],
            mid.get("ontology") or OntologyDefinition(),
            run_id=mid["run_id"],
            start=start,
            stop=stop,
            seconds=seconds,
        )
        return {
            "processed": result.documents_processed,
            "failed": result.failed_files,
            "pending": result.pending,
        }

    async def identify(
        self, state: dict[str, Any], cache: VectorCache | None, *, embed_misses: bool = True
    ) -> dict[str, Any]:
        """Gap finders and duplicate gate; skips gate when ``embed_misses`` is false."""
        mid = load_mid_state(state)
        item_count = len(mid["doc_paths"]) + len(mid.get("findings", []))
        if item_count > 0:
            await self._research.clean_run_duplicates(mid["run_id"], item_count)
        with self._dedup.cached(cache, embed_misses=embed_misses):
            identified: GapCouncilState = await self._council.identify(
                mid, gate_prior=embed_misses, defer_discards=True
            )
        return dump_mid_state(identified)

    async def finish(
        self, state: dict[str, Any], cache: VectorCache | None = None
    ) -> dict[str, Any]:
        """The second half inside the vector cache, then the save of the run with its profile."""
        return await finish_gap_stage(self._council, self._store, self._dedup, state, cache)
