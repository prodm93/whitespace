"""Embeddings already made for a job, kept so that later steps do not embed a text again."""

from __future__ import annotations


class VectorCache:
    """Vectors by text. ``added`` gives only the entries put since the cache was made."""

    def __init__(self, entries: dict[str, list[float]] | None = None) -> None:
        self._entries: dict[str, list[float]] = dict(entries or {})
        self._added: dict[str, list[float]] = {}

    def get(self, text: str) -> list[float] | None:
        return self._entries.get(text)

    def put(self, text: str, vector: list[float]) -> None:
        self._entries[text] = vector
        self._added[text] = vector

    def added(self) -> dict[str, list[float]]:
        return dict(self._added)

    def __len__(self) -> int:
        return len(self._entries)
