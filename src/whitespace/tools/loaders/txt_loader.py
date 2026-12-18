"""TXT loader (stdlib UTF-8 read)."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

from whitespace.tools.loaders._chunking import DEFAULT_CHUNK_CHARS, chunk_text_file

logger = logging.getLogger(__name__)


class TxtLoader:
    """Reads a plain-text file as UTF-8."""

    def load(self, path: str) -> str:
        p = Path(path)
        if not p.is_file():
            raise ValueError(f"Text file not found: {path}")
        return p.read_text(encoding="utf-8", errors="replace")

    def iter_chunks(self, path: str, max_chars: int = DEFAULT_CHUNK_CHARS) -> Iterator[str]:
        p = Path(path)
        if not p.is_file():
            raise ValueError(f"Text file not found: {path}")
        yield from chunk_text_file(p, max_chars=max_chars)
