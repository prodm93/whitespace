"""XLSX loader (openpyxl)."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

from openpyxl import load_workbook

from whitespace.tools.loaders._chunking import DEFAULT_CHUNK_CHARS, chunk_segments

logger = logging.getLogger(__name__)


class XlsxLoader:
    """Extracts text from an XLSX workbook, sheet by sheet."""

    def load(self, path: str) -> str:
        return "\n".join(self._iter_rows(path))

    def iter_chunks(self, path: str, max_chars: int = DEFAULT_CHUNK_CHARS) -> Iterator[str]:
        yield from chunk_segments(self._iter_rows(path), max_chars=max_chars, separator="\n")

    def _iter_rows(self, path: str) -> Iterator[str]:
        if not Path(path).is_file():
            raise ValueError(f"XLSX not found: {path}")
        try:
            workbook = load_workbook(path, read_only=True, data_only=True)
            try:
                for sheet in workbook.worksheets:
                    yield f"# Sheet: {sheet.title}"
                    for row in sheet.iter_rows(values_only=True):
                        cells = [str(c) for c in row if c is not None and str(c) != ""]
                        if cells:
                            yield " | ".join(cells)
            finally:
                workbook.close()
        except Exception as exc:
            logger.warning("XlsxLoader: best-effort extraction for %s (%s)", path, exc)
