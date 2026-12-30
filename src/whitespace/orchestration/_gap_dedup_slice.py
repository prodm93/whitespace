"""One slice of the gap analysis's duplicate filter over the texts of the run's findings."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from whitespace.error_report import error_place
from whitespace.tools._dedup_slices import Clock, dedup_scan
from whitespace.tools._vector_cache import VectorCache
from whitespace.tools.dedup import SemanticDeduplicator

logger = logging.getLogger(__name__)


async def scan_slice(
    dedup: SemanticDeduplicator,
    texts: list[str],
    progress: dict[str, Any] | None,
    cache: VectorCache | None,
    *,
    seconds: float,
    clock: Clock,
) -> tuple[list[int], int]:
    """The kept indexes and the next cursor after one slice that starts at ``progress``.

    With a cache nothing is embedded: a text missing from it keeps every text, so every
    slice and every replay decides alike. Vectors that cannot be had keep every text.
    """
    kept: list[int] = list(progress["kept"]) if progress else []
    start = int(progress["next"]) if progress else 0
    vectors = await _vectors(dedup, texts, cache)
    if vectors is None:
        return list(range(len(texts))), len(texts)
    return await asyncio.to_thread(
        dedup_scan, vectors, dedup.threshold, kept, start, seconds=seconds, clock=clock
    )


async def _vectors(
    dedup: SemanticDeduplicator, texts: list[str], cache: VectorCache | None
) -> list[list[float]] | None:
    try:
        with dedup.cached(cache, embed_misses=False):
            return await dedup.vectors(texts)
    except Exception as error:
        logger.error("GapStages: vectors unavailable; keeping all findings: %s", error_place(error))
        return None
