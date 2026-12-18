"""The gap history read once as JSON-ready lists, and the texts its memory and gate will embed."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

from _embedder_fakes import CountingEmbedder, FakeGraphiti

from whitespace.orchestration._gap_history import (
    assemble_gap_memory,
    history_texts,
    read_history,
)
from whitespace.orchestration._memory import load_gap_memory
from whitespace.orchestration._prior_output_gate import gate_against_prior
from whitespace.schemas.gap import CandidateGap, UnmetNeed
from whitespace.schemas.research import RawFinding
from whitespace.store.base import GapRun
from whitespace.tools._dedup_slices import embed_slice
from whitespace.tools._vector_cache import VectorCache
from whitespace.tools.dedup import SemanticDeduplicator

_TS = datetime(2026, 7, 1, tzinfo=UTC)


def _need(title: str) -> UnmetNeed:
    return UnmetNeed(
        title=title,
        description=f"Description of {title} " + "x" * 600,
        current_state="current",
        why_unmet="unmet",
    )


def _finding(title: str, domain: str) -> RawFinding:
    return RawFinding(
        title=title,
        content=f"content of {title}",
        source_type="paper",
        source_name="src",
        query=f"query {title}",
        found_at=_TS,
        domain=domain,
    )


def _store() -> MagicMock:
    store = MagicMock()
    store.list_gap_runs = AsyncMock(
        return_value=[
            GapRun(run_id="r1", timestamp=_TS, needs=[_need("Same need")], domain="batteries"),
            GapRun(run_id="r2", timestamp=_TS, needs=[_need("Other need")], domain="robotics"),
        ]
    )
    store.list_discards = AsyncMock(
        return_value=[
            {"title": "Same kill", "description": "d1", "reason": "r", "domain": "batteries"},
            {"title": "Other kill", "description": "d2", "reason": "r", "domain": "robotics"},
        ]
    )
    store.list_raw_findings = AsyncMock(
        return_value=[_finding("Same finding", "batteries"), _finding("Other finding", "robotics")]
    )
    return store


def _deduplicator(embedder: CountingEmbedder) -> SemanticDeduplicator:
    return SemanticDeduplicator(FakeGraphiti(embedder))  # type: ignore[arg-type]


async def test_the_history_is_json_ready_and_gives_the_same_memory_as_the_loader() -> None:
    store = _store()

    history = json.loads(json.dumps(await read_history(store)))
    from_history = await assemble_gap_memory(
        history, "Batteries", _deduplicator(CountingEmbedder())
    )
    from_loader = await load_gap_memory(store, "Batteries", _deduplicator(CountingEmbedder()))

    assert from_history == from_loader
    assert [f.title for f in from_history.prior_findings] == ["Same finding"]
    assert from_history.prior_queries == ["query Same finding"]


async def test_history_texts_hold_every_text_the_memory_and_the_gate_embed() -> None:
    store = _store()
    history = await read_history(store)
    texts = history_texts(history, "Batteries")
    embedder = CountingEmbedder()
    deduplicator = _deduplicator(embedder)
    _, vectors = await embed_slice(embedder, texts, 0)
    embedder.batches.clear()
    candidate = CandidateGap(title="New gap", description="new", source_model="m")

    with deduplicator.cached(VectorCache(vectors)):
        memory = await assemble_gap_memory(history, "Batteries", deduplicator)
        memory_calls = list(embedder.batches)
        await gate_against_prior(deduplicator, [candidate], memory.prior_texts)

    assert memory_calls == []
    assert embedder.batches == [["New gap: new"]]
    assert all(len(text) <= 512 for text in texts)
    assert not any("Same finding" in text for text in texts)
