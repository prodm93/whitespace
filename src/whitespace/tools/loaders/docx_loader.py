"""DOCX loader (streaming XML extraction over word/document.xml)."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterator
from pathlib import Path

from whitespace.tools.loaders._chunking import DEFAULT_CHUNK_CHARS, chunk_segments

logger = logging.getLogger(__name__)

_WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_TAG_P = f"{_WORD_NS}p"
_TAG_TBL = f"{_WORD_NS}tbl"
_TAG_TR = f"{_WORD_NS}tr"
_TAG_TC = f"{_WORD_NS}tc"
_TAG_T = f"{_WORD_NS}t"
_TAG_TAB = f"{_WORD_NS}tab"
_TAG_BR = f"{_WORD_NS}br"
_TAG_CR = f"{_WORD_NS}cr"


def _paragraph_text(elem: ET.Element) -> str:
    parts: list[str] = []
    for node in elem.iter():
        if node.tag == _TAG_T and node.text:
            parts.append(node.text)
        elif node.tag == _TAG_TAB:
            parts.append("\t")
        elif node.tag in (_TAG_BR, _TAG_CR):
            parts.append("\n")
    return "".join(parts).strip()


def _cell_text(tc: ET.Element) -> str:
    paras = [_paragraph_text(p) for p in tc.findall(_TAG_P)]
    return "\n".join(text for text in paras if text)


class DocxLoader:
    """Streams paragraph and table text from a DOCX archive in bounded memory."""

    def load(self, path: str) -> str:
        return "\n".join(self._iter_parts(path))

    def iter_chunks(self, path: str, max_chars: int = DEFAULT_CHUNK_CHARS) -> Iterator[str]:
        yield from chunk_segments(self._iter_parts(path), max_chars=max_chars, separator="\n")

    def _iter_parts(self, path: str) -> Iterator[str]:
        if not Path(path).is_file():
            raise ValueError(f"DOCX not found: {path}")
        try:
            with (
                zipfile.ZipFile(path) as archive,
                archive.open("word/document.xml") as stream,
            ):
                table_depth = 0
                for event, elem in ET.iterparse(stream, events=("start", "end")):
                    if event == "start":
                        if elem.tag == _TAG_TBL:
                            table_depth += 1
                        continue
                    if elem.tag == _TAG_TBL:
                        table_depth = max(0, table_depth - 1)
                        elem.clear()
                    elif elem.tag == _TAG_P and table_depth == 0:
                        text = _paragraph_text(elem)
                        elem.clear()
                        if text:
                            yield text
                    elif elem.tag == _TAG_TR:
                        cells = [_cell_text(tc) for tc in elem.findall(_TAG_TC)]
                        line = " | ".join(c for c in cells if c)
                        elem.clear()
                        if line:
                            yield line
        except Exception as exc:
            logger.warning("DocxLoader: best-effort extraction for %s (%s)", path, exc)
