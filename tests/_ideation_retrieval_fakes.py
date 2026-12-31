"""A graph that answers the strict reads from a script, for the ideation retrieval tests."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

from whitespace.agents._ideation_retrieval import IdeationRetrieval, RetrievalLimits
from whitespace.domain import Edge
from whitespace.tools.graph.episodes import SourceText

OWNER = "u1"


def edge(name: str, *episodes: str, **properties: Any) -> Edge:
    return Edge(
        id=name,
        edge_type="LIMITS",
        source_id=f"{name}-from",
        target_id=f"{name}-to",
        properties={"fact": f"fact {name}", "episodes": list(episodes), **properties},
    )


class ScriptedGraph:
    """Finds the facts whose key is in the query; ``before`` runs ahead of each search.

    ``running`` counts the reads of every kind that have not ended, also those left behind.
    """

    def __init__(
        self,
        facts: dict[str, list[Edge] | Exception] | None = None,
        *,
        before: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self.facts = facts or {}
        self.before = before
        self.queries: list[str] = []
        self.owners: set[str] = set()
        self.name_reads: list[list[str]] = []
        self.source_reads: list[list[str]] = []
        self.unknown_nodes: set[str] = set()
        self.unknown_sources: set[str] = set()
        self.name_error: Exception | None = None
        self.name_delay = 0.0
        self.source_error: Exception | None = None
        self.source_delay = 0.0
        self.running = 0
        self.most_running = 0

    @contextmanager
    def _read(self, group_id: str) -> Iterator[None]:
        self.owners.add(group_id)
        self.running += 1
        self.most_running = max(self.most_running, self.running)
        try:
            yield
        finally:
            self.running -= 1

    async def search_facts(self, query: str, group_id: str, *, limit: int) -> list[Edge]:
        self.queries.append(query)
        with self._read(group_id):
            await asyncio.sleep(0)
            if self.before is not None:
                await self.before(query)
        for key, found in self.facts.items():
            if key in query:
                if isinstance(found, Exception):
                    raise found
                return found[:limit]
        return []

    async def read_names(self, uuids: list[str], group_id: str) -> dict[str, str]:
        self.name_reads.append(list(uuids))
        with self._read(group_id):
            await asyncio.sleep(self.name_delay)
        if self.name_error is not None:
            raise self.name_error
        return {i: f"name {i}" for i in uuids if i not in self.unknown_nodes}

    async def read_sources(
        self, episode_uuids: list[str], group_id: str, *, chars: int
    ) -> dict[str, SourceText]:
        self.source_reads.append(list(episode_uuids))
        with self._read(group_id):
            await asyncio.sleep(self.source_delay)
        if self.source_error is not None:
            raise self.source_error
        return {
            i: SourceText(name=f"{i}.pdf", excerpt=f"text of {i}", clipped=False, date="2026-02-01")
            for i in episode_uuids
            if i not in self.unknown_sources
        }

    def retrieval(self, **limits: Any) -> IdeationRetrieval:
        tools = SimpleNamespace(edges=self, nodes=self, episodes=self)
        return IdeationRetrieval(tools, OWNER, RetrievalLimits(**limits))  # type: ignore[arg-type]
