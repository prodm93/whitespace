"""Dispatcher that routes documents to the appropriate format-specific loader.

JSON is omitted; ``GraphAgent`` reads ``.json`` files directly and feeds them
to ``add_episode(..., source=EpisodeType.json)``, preserving structure for
Graphiti's native entity/relationship extraction.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncGenerator, Iterator
from pathlib import Path
from typing import Any

from whitespace.tools.loaders._chunking import DEFAULT_CHUNK_CHARS
from whitespace.tools.loaders.csv_loader import CsvLoader
from whitespace.tools.loaders.docx_loader import DocxLoader
from whitespace.tools.loaders.pdf_loader import PdfLoader
from whitespace.tools.loaders.txt_loader import TxtLoader
from whitespace.tools.loaders.xlsx_loader import XlsxLoader

logger = logging.getLogger(__name__)

_LOADERS: dict[str, type] = {
    ".pdf": PdfLoader,
    ".csv": CsvLoader,
    ".docx": DocxLoader,
    ".xlsx": XlsxLoader,
    ".txt": TxtLoader,
}
_END = object()


class DocumentLoader:
    """Dispatches document loading to the appropriate format-specific loader."""

    async def load(self, path: str) -> str:
        """Load a document and return its text content.

        Underlying parsers are sync and CPU-bound; ``asyncio.to_thread``
        keeps the event loop free.
        """
        return await asyncio.to_thread(self._load_sync, path)

    async def iter_chunks(
        self, path: str, max_chars: int = DEFAULT_CHUNK_CHARS
    ) -> AsyncGenerator[str, None]:
        """Yield bounded text chunks from a document without holding the full file in memory."""
        loader_cls = self._loader_for(path)
        logger.info("Streaming %s with %s", path, loader_cls.__name__)
        iterator: Iterator[str] = loader_cls().iter_chunks(path, max_chars=max_chars)
        cancelled = threading.Event()
        closed = False
        in_thread = False

        def _close_iter() -> None:
            nonlocal closed
            if closed:
                return
            closed = True
            close = getattr(iterator, "close", None)
            if callable(close):
                close()

        def _pull_next() -> Any:
            item = next(iterator, _END)
            if item is _END or cancelled.is_set():
                _close_iter()
                return _END
            return item

        try:
            while True:
                in_thread = True
                item: Any = await asyncio.to_thread(_pull_next)
                in_thread = False
                if item is _END:
                    break
                yield str(item)
        finally:
            cancelled.set()
            if not in_thread and not closed:
                await asyncio.to_thread(_close_iter)

    def _loader_for(self, path: str) -> type:
        suffix = Path(path).suffix.lower()
        loader_cls = _LOADERS.get(suffix)
        if loader_cls is None:
            raise ValueError(f"Unsupported document format: {suffix}")
        return loader_cls

    def _load_sync(self, path: str) -> str:
        loader_cls = self._loader_for(path)
        logger.info("Loading %s with %s", path, loader_cls.__name__)
        result: str = loader_cls().load(path)
        return result
