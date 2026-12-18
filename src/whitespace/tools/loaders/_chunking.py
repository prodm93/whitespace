"""Streaming text chunking helpers that keep loader memory bounded."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from pathlib import Path

DEFAULT_CHUNK_CHARS = 80_000


def chunk_segments(
    segments: Iterable[str],
    max_chars: int = DEFAULT_CHUNK_CHARS,
    separator: str = "\n",
) -> Iterator[str]:
    """Yield joined batches of ``segments`` without holding the full document in memory."""
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    buf: list[str] = []
    size = 0
    sep_len = len(separator)
    for segment in segments:
        if not segment:
            continue
        if len(segment) > max_chars:
            if buf:
                yield separator.join(buf)
                buf.clear()
                size = 0
            for start in range(0, len(segment), max_chars):
                yield segment[start : start + max_chars]
            continue
        added = len(segment) + (sep_len if buf else 0)
        if buf and size + added > max_chars:
            yield separator.join(buf)
            buf.clear()
            size = 0
            added = len(segment)
        buf.append(segment)
        size += added
    if buf:
        yield separator.join(buf)


def chunk_text_file(path: Path, max_chars: int = DEFAULT_CHUNK_CHARS) -> Iterator[str]:
    """Stream a UTF-8 text file in bounded chunks, breaking on line boundaries when possible."""
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    with path.open("r", encoding="utf-8", errors="replace") as handle:

        def _bounded_lines() -> Iterator[str]:
            while True:
                part = handle.readline(max_chars)
                if not part:
                    break
                yield part

        yield from chunk_segments(_bounded_lines(), max_chars=max_chars, separator="")
