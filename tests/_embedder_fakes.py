"""A counting embedder, a stepping clock and a Graphiti stand-in that holds only the embedder."""

from __future__ import annotations

import asyncio
import math


class CountingEmbedder:
    """Gives each text a fixed vector made from its text, and records every batch it got."""

    def __init__(self, delay: float = 0.0) -> None:
        self.batches: list[list[str]] = []
        self._delay = delay

    async def create_batch(self, texts: list[str]) -> list[list[float]]:
        self.batches.append(list(texts))
        if self._delay:
            await asyncio.sleep(self._delay)
        return [vector_of(text) for text in texts]

    def embedded(self) -> list[str]:
        return [text for batch in self.batches for text in batch]


def vector_of(text: str) -> list[float]:
    angle = (sum(map(ord, text)) % 360) * math.pi / 180
    return [math.cos(angle), math.sin(angle)]


class StepClock:
    """A clock that moves one second each time it is read."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        self.now += 1.0
        return self.now


class FakeGraphiti:
    """Stands in for ``GraphitiClient`` where only ``graphiti.embedder`` is read."""

    def __init__(self, embedder: CountingEmbedder) -> None:
        self.graphiti = self
        self.embedder = embedder
