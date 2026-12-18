"""CSV loader (stdlib csv)."""

from __future__ import annotations

import csv
import logging
import sys
from collections.abc import Iterator
from pathlib import Path

from whitespace.tools.loaders._chunking import DEFAULT_CHUNK_CHARS, chunk_segments

logger = logging.getLogger(__name__)
_MIN_FIELD_LIMIT = min(sys.maxsize, 64 * 1024 * 1024)


class CsvLoader:
    """Reads a CSV and renders rows as a single readable string."""

    def load(self, path: str) -> str:
        return "\n".join(self._iter_rows(path))

    def iter_chunks(self, path: str, max_chars: int = DEFAULT_CHUNK_CHARS) -> Iterator[str]:
        yield from chunk_segments(self._iter_rows(path), max_chars=max_chars, separator="\n")

    def _iter_rows(self, path: str) -> Iterator[str]:
        p = Path(path)
        if not p.is_file():
            raise ValueError(f"CSV not found: {path}")
        try:
            if csv.field_size_limit() < _MIN_FIELD_LIMIT:
                csv.field_size_limit(_MIN_FIELD_LIMIT)
            with p.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                reader = csv.reader(fh)
                header: list[str] | None = None
                for index, row in enumerate(reader):
                    if index == 0:
                        header = row
                        yield " | ".join(row)
                        continue
                    if header is not None and len(row) == len(header):
                        yield ", ".join(f"{h}: {v}" for h, v in zip(header, row, strict=True) if v)
                    else:
                        yield " | ".join(row)
        except Exception as exc:
            logger.warning("CsvLoader: best-effort extraction for %s (%s)", path, exc)
