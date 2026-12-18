"""The duplicate filter in slices with a cursor, and the vector cache that spares re-embedding."""

from __future__ import annotations

import math
from typing import Any

import pytest
from _embedder_fakes import CountingEmbedder, FakeGraphiti, StepClock, vector_of

from whitespace.schemas.research import RawFinding
from whitespace.tools._dedup_slices import dedup_scan, embed_slice
from whitespace.tools._vector_cache import VectorCache
from whitespace.tools.dedup import SemanticDeduplicator, dedup_texts


def _deduplicator(embedder: CountingEmbedder) -> SemanticDeduplicator:
    return SemanticDeduplicator(FakeGraphiti(embedder))  # type: ignore[arg-type]


def _finding(index: int) -> RawFinding:
    return RawFinding(
        title=f"Finding {index}",
        content=f"text of finding {index}",
        source_type="web",
        source_name="example.org",
        query="q",
    )


def _vectors(count: int) -> list[list[float]]:
    return [[math.cos(i * 0.37), math.sin(i * 0.37)] for i in range(count)]


def test_a_scan_in_slices_keeps_the_same_list_as_one_scan() -> None:
    vectors = _vectors(60)
    whole, end = dedup_scan(vectors, 0.99, [], 0)

    kept: list[int] = []
    cursor, calls = 0, 0
    while cursor < len(vectors):
        assert calls < len(vectors), "dedup_scan made no progress"
        clock = StepClock()
        before = cursor
        kept, cursor = dedup_scan(vectors, 0.99, kept, cursor, seconds=6.5, clock=clock)
        assert cursor > before
        calls += 1

    assert (end, kept) == (60, whole)
    assert len(whole) < 60
    assert calls == 9


async def test_embed_slices_stop_between_chunks_and_resume_with_each_text_embedded_once() -> None:
    texts = [f"text {i}" for i in range(150)]
    embedder = CountingEmbedder()
    vectors: dict[str, list[float]] = {}

    cursor, slices = 0, 0
    while cursor < len(texts):
        assert slices < len(texts), "embed_slice made no progress"
        before = cursor
        cursor, part = await embed_slice(
            embedder, texts, cursor, seconds=2.5, chunk=64, clock=StepClock()
        )
        assert cursor > before
        vectors.update(part)
        slices += 1

    assert slices == 2
    assert embedder.embedded() == texts
    assert vectors == {text: vector_of(text) for text in texts}


async def test_a_chunk_cut_by_the_time_is_not_kept() -> None:
    embedder = CountingEmbedder(delay=1.0)

    cursor, part = await embed_slice(embedder, ["a", "b"], 0, seconds=0.05)

    assert (cursor, part) == (0, {})


async def test_with_no_time_limit_a_slice_embeds_to_the_end() -> None:
    texts = [f"t{i}" for i in range(130)]
    embedder = CountingEmbedder()

    cursor, part = await embed_slice(embedder, texts, 10)

    assert cursor == 130
    assert list(part) == texts[10:]
    assert [len(batch) for batch in embedder.batches] == [64, 56]


async def test_with_every_text_in_the_cache_no_embedding_is_made() -> None:
    findings = [_finding(i) for i in range(5)]
    _, texts = dedup_texts(findings)
    others = ["other one", "other two"]
    cache = VectorCache({text: vector_of(text) for text in texts + others})
    embedder = CountingEmbedder()
    deduplicator = _deduplicator(embedder)

    with deduplicator.cached(cache):
        kept = await deduplicator.dedup(findings)
        scores = await deduplicator.score_against(texts[:2], others)
        best = await deduplicator.score_against_with_best(texts[:2], others)

    assert embedder.batches == []
    assert kept == await _deduplicator(CountingEmbedder()).dedup(findings)
    assert len(scores) == 2
    assert [text for _, text in best] != ["", ""]


async def test_with_201_texts_missing_nothing_is_embedded_and_everything_is_kept() -> None:
    findings = [_finding(i) for i in range(201)]
    _, texts = dedup_texts(findings)
    embedder = CountingEmbedder()
    deduplicator = _deduplicator(embedder)

    with deduplicator.cached(VectorCache()):
        kept = await deduplicator.dedup(findings)
        scores = await deduplicator.score_against(texts, ["reference"])
        best = await deduplicator.score_against_with_best(texts, ["reference"])

    assert kept == findings
    assert scores == [0.0] * 201
    assert best == [(0.0, "")] * 201
    assert embedder.batches == []


async def test_with_200_texts_missing_they_are_embedded_in_one_call_and_cached() -> None:
    findings = [_finding(i) for i in range(200)]
    _, texts = dedup_texts(findings)
    embedder = CountingEmbedder()
    deduplicator = _deduplicator(embedder)
    cache = VectorCache()

    with deduplicator.cached(cache):
        await deduplicator.dedup(findings)

    assert embedder.batches == [texts]
    assert cache.added() == {text: vector_of(text) for text in texts}
    assert len(cache) == 200


async def test_the_cache_is_set_only_inside_its_block() -> None:
    findings = [_finding(i) for i in range(3)]
    _, texts = dedup_texts(findings)
    embedder = CountingEmbedder()
    deduplicator = _deduplicator(embedder)

    with deduplicator.cached(VectorCache({text: vector_of(text) for text in texts})):
        await deduplicator.dedup(findings)
    await deduplicator.dedup(findings)

    assert embedder.batches == [texts]


def test_a_cache_built_with_entries_reports_only_the_ones_put_later() -> None:
    cache = VectorCache({"old": [1.0, 0.0]})
    cache.put("new", [0.0, 1.0])

    assert cache.get("old") == [1.0, 0.0]
    assert cache.get("missing") is None
    assert cache.added() == {"new": [0.0, 1.0]}
    assert len(cache) == 2


async def test_short_embedding_response_falls_back_and_keeps_all_findings() -> None:
    class _ShortEmbedder:
        async def create_batch(self, texts: list[str]) -> list[list[float]]:
            return [[1.0, 0.0]]

    deduplicator = SemanticDeduplicator(FakeGraphiti(_ShortEmbedder()))  # type: ignore[arg-type]
    findings = [_finding(1), _finding(2)]

    kept = await deduplicator.dedup(findings)
    scores = await deduplicator.score_against(["a", "b"], ["ref"])
    best = await deduplicator.score_against_with_best(["a", "b"], ["ref"])

    assert kept == findings
    assert scores == [0.0, 0.0]
    assert best == [(0.0, ""), (0.0, "")]

    cache = VectorCache()
    with deduplicator.cached(cache):
        cached_scores = await deduplicator.score_against(["a", "b"], ["ref"])
    assert cached_scores == [0.0, 0.0]
    assert len(cache) == 0


@pytest.mark.parametrize("chunk", [0, -1])
async def test_embed_slice_rejects_nonpositive_chunk(chunk: int) -> None:
    embedder: Any = CountingEmbedder()
    with pytest.raises(ValueError, match="chunk"):
        await embed_slice(embedder, ["a"], 0, chunk=chunk)


async def test_slice_helpers_reject_negative_start() -> None:
    embedder: Any = CountingEmbedder()
    with pytest.raises(ValueError, match="start"):
        await embed_slice(embedder, ["a"], -1, chunk=1)
    with pytest.raises(ValueError, match="start"):
        dedup_scan([[1.0, 0.0]], 0.9, [], -1)
