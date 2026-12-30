"""Semantic deduplication of research findings.

Crude by design: embed each finding once, drop any finding whose cosine
similarity to an already-kept finding exceeds the threshold. Embedding
comparison costs near nothing next to the pipeline's LLM spend, and the
expensive judgment stays with the council critics.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from whitespace.error_report import error_place
from whitespace.graph.graphiti_client import GraphitiClient
from whitespace.schemas.research import RawFinding
from whitespace.tools._dedup_slices import _cosine, dedup_scan
from whitespace.tools._vector_cache import VectorCache

logger = logging.getLogger(__name__)

_SIMILARITY_THRESHOLD = 0.90
EMBED_CHARS = 512
_MAX_MISSES = 200


class MissingVectorsError(Exception):
    """More texts are missing from the vector cache than one call may embed."""


class SemanticDeduplicator:
    """Drops near-duplicate findings using the Graphiti embedder.

    Inside ``cached(cache)`` every embedding is looked up in the cache first. At most
    ``max_misses`` texts that are not in it are embedded in one call; more raise
    ``MissingVectorsError`` and embed nothing, and each caller's own failure branch applies.
    With ``embed_misses=False`` any text not in the cache raises it.
    """

    def __init__(
        self,
        graphiti: GraphitiClient,
        threshold: float = _SIMILARITY_THRESHOLD,
        max_misses: int = _MAX_MISSES,
    ) -> None:
        self._graphiti = graphiti
        self._threshold = threshold
        self._max_misses = max_misses
        self._cache: VectorCache | None = None
        self._embed_misses = True

    @property
    def embedder(self) -> Any:
        return self._graphiti.graphiti.embedder

    @property
    def threshold(self) -> float:
        return self._threshold

    async def vectors(self, texts: list[str]) -> list[list[float]]:
        """The vectors of ``texts`` in order, through the cache when one is set."""
        return await self._embed(texts)

    @contextmanager
    def cached(self, cache: VectorCache | None, *, embed_misses: bool = True) -> Iterator[None]:
        """Use ``cache`` for the calls inside the block, then put the old values back."""
        previous = self._cache, self._embed_misses
        self._cache, self._embed_misses = cache, embed_misses
        try:
            yield
        finally:
            self._cache, self._embed_misses = previous

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        embedder = self.embedder
        cache = self._cache
        if cache is None:
            vectors: list[list[float]] = await embedder.create_batch(texts)
            if len(vectors) != len(texts):
                raise ValueError(f"Embedder returned {len(vectors)} vectors for {len(texts)} texts")
            return vectors
        missing = list(dict.fromkeys(text for text in texts if cache.get(text) is None))
        limit = self._max_misses if self._embed_misses else 0
        if len(missing) > limit:
            raise MissingVectorsError(
                f"{len(missing)} texts are not in the vector cache; the limit is {limit}"
            )
        if missing:
            made = await embedder.create_batch(missing)
            if len(made) != len(missing):
                raise ValueError(f"Embedder returned {len(made)} vectors for {len(missing)} texts")
            for text, vector in zip(missing, made, strict=True):
                cache.put(text, list(vector))
        return [cache.get(text) or [] for text in texts]

    async def dedup(self, findings: list[RawFinding]) -> list[RawFinding]:
        if len(findings) < 2:
            return findings

        unique, texts = dedup_texts(findings)
        try:
            vectors = await self._embed(texts)
        except Exception as error:
            logger.error(
                "SemanticDeduplicator: embedding failed; keeping all findings: %s",
                error_place(error),
            )
            return unique

        indexes, _ = dedup_scan(vectors, self._threshold, [], 0)
        kept = [unique[index] for index in indexes]
        logger.info(
            "SemanticDeduplicator: %d findings -> %d after dedup",
            len(findings),
            len(kept),
        )
        return kept

    async def score_against(self, texts: list[str], reference: list[str]) -> list[float]:
        """Each text's max cosine against the reference set.

        Returns 0.0 for all texts on embedding failure (fail-open: callers
        keep everything rather than silently gating on an error).
        """
        if not texts or not reference:
            return [0.0] * len(texts)
        try:
            vectors = await self._embed([t[:EMBED_CHARS] for t in texts + reference])
        except Exception as error:
            logger.error(
                "SemanticDeduplicator: embedding failed; returning 0.0 scores: %s",
                error_place(error),
            )
            return [0.0] * len(texts)
        text_vecs = vectors[: len(texts)]
        ref_vecs = vectors[len(texts) :]
        return [max(_cosine(tv, rv) for rv in ref_vecs) for tv in text_vecs]

    async def score_against_with_best(
        self, texts: list[str], reference: list[str]
    ) -> list[tuple[float, str]]:
        """(max cosine, best-matching reference text) per text.

        Returns (0.0, '') for all texts on embedding failure.
        """
        if not texts or not reference:
            return [(0.0, "")] * len(texts)
        try:
            vectors = await self._embed([t[:EMBED_CHARS] for t in texts + reference])
        except Exception as error:
            logger.error(
                "SemanticDeduplicator: embedding failed; returning 0.0 scores: %s",
                error_place(error),
            )
            return [(0.0, "")] * len(texts)
        text_vecs = vectors[: len(texts)]
        ref_vecs = vectors[len(texts) :]
        result: list[tuple[float, str]] = []
        for tv in text_vecs:
            sims = [_cosine(tv, rv) for rv in ref_vecs]
            best_idx = max(range(len(sims)), key=lambda i: sims[i])
            result.append((sims[best_idx], reference[best_idx]))
        return result

    async def similarity_matrix(self, texts: list[str]) -> list[list[float]]:
        """Pairwise cosine similarity between every pair of texts.

        Raises on embedding failure so callers can report the check as
        unavailable instead of treating it as "no similarity".
        """
        if not texts:
            return []
        vectors = await self._embed([t[:EMBED_CHARS] for t in texts])
        if len(vectors) != len(texts):
            raise ValueError(f"Embedder returned {len(vectors)} vectors for {len(texts)} texts")
        return [[_cosine(a, b) for b in vectors] for a in vectors]


def dedup_texts(findings: list[RawFinding]) -> tuple[list[RawFinding], list[str]]:
    """Cheap first pass: drop byte-identical texts before embedding.

    Returns the findings left and their texts, each cut to the characters that are embedded.
    """
    unique: list[RawFinding] = []
    texts: list[str] = []
    seen: set[str] = set()
    for finding in findings:
        text = f"{finding.title}\n{finding.content}"[:EMBED_CHARS]
        if text in seen:
            continue
        seen.add(text)
        unique.append(finding)
        texts.append(text)
    return unique, texts
