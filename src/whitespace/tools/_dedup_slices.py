"""Embedding and the duplicate scan in slices: each call works until its time is used and
returns the cursor where the next call goes on."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from typing import Any

from whitespace.timebox import TimeBoxExceeded, within

Clock = Callable[[], float]


async def embed_slice(
    embedder: Any,
    texts: list[str],
    start: int,
    *,
    seconds: float | None = None,
    chunk: int = 64,
    clock: Clock = time.monotonic,
) -> tuple[int, dict[str, list[float]]]:
    """Embed ``texts[start:]`` ``chunk`` at a time until the time is used.

    Each chunk runs in a time box of the time left; a chunk that is cut is not kept.
    Returns the index of the first text not embedded and the new vectors by text.
    ``seconds=None`` embeds to the end. An error of the embedder comes out unchanged.
    """
    if start < 0:
        raise ValueError(f"start must be non-negative; got {start}")
    if chunk <= 0:
        raise ValueError(f"chunk must be positive; got {chunk}")
    began = clock()
    index = start
    vectors: dict[str, list[float]] = {}
    while index < len(texts):
        batch = texts[index : index + chunk]
        if seconds is None:
            part = await embedder.create_batch(batch)
        else:
            left = seconds - (clock() - began)
            if left <= 0:
                break
            try:
                part = await within(embedder.create_batch(batch), left)
            except TimeBoxExceeded:
                break
        if len(part) != len(batch):
            raise ValueError(f"Embedder returned {len(part)} vectors for {len(batch)} texts")
        for text, vector in zip(batch, part, strict=True):
            vectors[text] = list(vector)
        index += len(batch)
    return index, vectors


def dedup_scan(
    vectors: list[list[float]],
    threshold: float,
    kept: list[int],
    start: int,
    *,
    seconds: float | None = None,
    clock: Clock = time.monotonic,
) -> tuple[list[int], int]:
    """Keep each vector, from ``start`` on, that is below ``threshold`` against every kept one.

    ``kept`` holds the indexes kept so far. The clock is read after each candidate, and the
    scan stops when ``seconds`` are used. Returns the kept indexes and the next index; a
    result made in several calls is the same list as the result of one call.
    """
    if start < 0:
        raise ValueError(f"start must be non-negative; got {start}")
    began = clock()
    kept = list(kept)
    index = start
    while index < len(vectors):
        vector = vectors[index]
        if not any(_cosine(vector, vectors[other]) >= threshold for other in kept):
            kept.append(index)
        index += 1
        if seconds is not None and clock() - began >= seconds:
            break
    return kept, index


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0
