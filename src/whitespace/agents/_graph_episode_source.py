"""The episode text of one uploaded file: JSON as JSON, text as text, anything else extracted."""

from __future__ import annotations

import json
from pathlib import Path

from graphiti_core.nodes import EpisodeType

from whitespace.tools.document_loader import DocumentLoader
from whitespace.tools.json_reader import JsonReader
from whitespace.tools.text_reader import TextReader


class EpisodeSource:
    """Reads a file into ``(episode body, episode type, source description)``.

    ``.json`` must parse and hold content; ``.txt`` is read as UTF-8; any other suffix goes
    through ``DocumentLoader``. An empty result raises ``ValueError``.
    """

    def __init__(self, loader: DocumentLoader) -> None:
        self._loader = loader
        self._json_reader = JsonReader()
        self._text_reader = TextReader()

    async def read(self, path: str) -> tuple[str, EpisodeType, str]:
        suffix = Path(path).suffix.lower()
        name = Path(path).name
        if suffix == ".json":
            episode_body = await self._json_reader.read_text(path)
            if not episode_body.strip():
                raise ValueError(f"JSON document is empty: {name}")
            parsed = json.loads(episode_body)
            if parsed is None or parsed == {} or parsed == []:
                raise ValueError(f"JSON document has no content: {name}")
            return episode_body, EpisodeType.json, f"JSON document: {name}"

        if suffix == ".txt":
            episode_body = await self._text_reader.read(path)
            if not episode_body.strip():
                raise ValueError(f"Text document is empty: {name}")
            return episode_body, EpisodeType.text, f"Text document: {name}"

        episode_body = await self._loader.load(path)
        if not episode_body.strip():
            raise ValueError(f"Document yielded no extractable text: {name}")
        return episode_body, EpisodeType.text, f"Document: {name}"
