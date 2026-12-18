"""PDF loader (pdfplumber)."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pdfplumber

from whitespace.tools.loaders._chunking import DEFAULT_CHUNK_CHARS, chunk_segments

logger = logging.getLogger(__name__)


class PdfLoader:
    """Extracts text from a PDF file, page by page."""

    def load(self, path: str) -> str:
        return "\n\n".join(self._iter_pages(path))

    def iter_chunks(self, path: str, max_chars: int = DEFAULT_CHUNK_CHARS) -> Iterator[str]:
        yield from chunk_segments(self._iter_pages(path), max_chars=max_chars, separator="\n\n")

    def _iter_pages(self, path: str) -> Iterator[str]:
        if not Path(path).is_file():
            raise ValueError(f"PDF not found: {path}")
        try:
            with pdfplumber.open(path) as pdf:
                for index, page in enumerate(pdf.pages):
                    try:
                        text = page.extract_text() or ""
                    except Exception:
                        logger.warning("PdfLoader: skipping unreadable page %d in %s", index, path)
                        text = ""
                    finally:
                        page.close()
                    if text:
                        yield text
        except Exception as exc:
            logger.warning("PdfLoader: best-effort extraction for %s (%s)", path, exc)
