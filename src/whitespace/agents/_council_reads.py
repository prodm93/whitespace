"""One owner's graph as the council tools read it: bounded, checked and complete with names."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import TypeVar

from graphiti_core.search.search_utils_helpers import MAX_QUERY_LENGTH

from whitespace.agents._evidence_build import in_turns, record_of, source_of
from whitespace.agents._graph_action_inputs import (
    ENTITY_LIMIT,
    FACT_LIMIT,
    INSPECT_LIMIT,
    SOURCE_LIMIT,
)
from whitespace.agents._graph_evidence import EXCERPT_CHARS, EvidenceRecord, EvidenceSource
from whitespace.domain import Edge, Node
from whitespace.retrieval_errors import CouncilReadError, RetrievalOwnershipError
from whitespace.tools.graph.episodes import SourceText
from whitespace.tools.graph_tools import GraphTools

T = TypeVar("T")

READ_CHARS = 4_000
# Graphiti skips a full-text read at the limit, including one term for the owner.
_EPISODE_WORDS = MAX_QUERY_LENGTH - 2
# A centre can bring a match forward only when the match is among these candidates.
_CENTER_CANDIDATES = 2


@dataclass(frozen=True, slots=True)
class Facts:
    """Facts, best first, with their named ends and the start of their sources."""

    records: tuple[EvidenceRecord, ...]
    sources: tuple[EvidenceSource, ...]


class CouncilReads:
    def __init__(
        self, tools: GraphTools, owner: str, *, check: Callable[[], None] | None = None
    ) -> None:
        self._tools = tools
        self._owner = owner
        self._check = check

    async def checked(self, operation: Callable[[], Awaitable[T]]) -> T:
        """Check the same deadline on both sides of a read, including recoverable failures."""
        if self._check is None:
            return await operation()
        self._check()
        try:
            result = await operation()
        except (CouncilReadError, TimeoutError):
            self._check()
            raise
        self._check()
        return result

    async def facts(self, query: str, center: str | None) -> Facts:
        limit = FACT_LIMIT * (1 if center is None else _CENTER_CANDIDATES)
        edges = await self.checked(
            lambda: self._tools.edges.search_facts(query, self._owner, limit=limit)
        )
        if center is not None:
            edges = await self._nearest_first(edges, center, _ends)
        return await self._complete(edges[:FACT_LIMIT])

    async def facts_at(self, entity: str) -> Facts:
        return await self._complete(
            await self.checked(
                lambda: self._tools.edges.incident_facts(entity, self._owner, limit=INSPECT_LIMIT)
            )
        )

    async def entities(self, query: str, center: str | None) -> list[Node]:
        limit = ENTITY_LIMIT * (1 if center is None else _CENTER_CANDIDATES)
        nodes = await self.checked(
            lambda: self._tools.nodes.search_entities(query, self._owner, limit=limit)
        )
        if center is not None:
            nodes = await self._nearest_first(nodes, center, lambda node: (node.id,))
        return nodes[:ENTITY_LIMIT]

    async def match(self, name: str) -> tuple[Node, bool] | None:
        return await self.checked(lambda: self._tools.nodes.match_entity(name, self._owner))

    async def sources(self, query: str) -> list[EvidenceSource]:
        """Search every word and interleave distinct sources by rank across batches."""
        words = query.split()
        texts: dict[str, SourceText] = {}
        rankings = []
        for offset in range(0, len(words), _EPISODE_WORDS):
            part = " ".join(words[offset : offset + _EPISODE_WORDS])
            found = await self._search_sources(part)
            texts.update(found)
            rankings.append([source_id for source_id, _ in found])
        return [source_of(i, texts) for i in in_turns(rankings, SOURCE_LIMIT)]

    async def _search_sources(self, query: str) -> list[tuple[str, SourceText]]:
        return await self.checked(
            lambda: self._tools.nodes.search_sources(
                query, self._owner, limit=SOURCE_LIMIT, chars=EXCERPT_CHARS
            )
        )

    async def nearest(self, query: str, limit: int) -> list[str]:
        """The IDs of the entities that fit ``query`` best, for a search among groups."""
        nodes = await self.checked(
            lambda: self._tools.nodes.search_entities(query, self._owner, limit=limit)
        )
        return [node.id for node in nodes]

    async def with_sources(self, edges: list[Edge], names: dict[str, str]) -> Facts:
        """Facts whose named ends are known, with the start of their sources."""
        wanted = in_turns((edge.properties.get("episodes", ()) for edge in edges), FACT_LIMIT)
        texts: dict[str, SourceText] | None = {}
        try:
            if wanted:
                texts = await self.checked(
                    lambda: self._tools.episodes.read_sources(
                        wanted, self._owner, chars=EXCERPT_CHARS
                    )
                )
        except CouncilReadError:
            texts = None
        return Facts(
            tuple(record_of(edge, names, wanted) for edge in edges),
            tuple(source_of(source_id, texts) for source_id in wanted),
        )

    async def source(self, source_id: str) -> EvidenceSource:
        """The start of one source, or the source marked as missing."""
        texts = await self.checked(
            lambda: self._tools.episodes.read_sources([source_id], self._owner, chars=READ_CHARS)
        )
        return source_of(source_id, texts)

    async def _nearest_first(
        self, items: list[T], center: str, ends: Callable[[T], Iterable[str]]
    ) -> list[T]:
        """Items at ``center``, then those one fact away, then the rest, each in its order."""
        others = {end for item in items for end in ends(item)} - {center}
        near = await self.checked(
            lambda: self._tools.edges.neighbours(center, sorted(others), self._owner)
        )

        def distance(item: T) -> int:
            return min(0 if end == center else 1 if end in near else 2 for end in ends(item))

        return sorted(items, key=distance)

    async def _complete(self, edges: list[Edge]) -> Facts:
        if not edges:
            return Facts((), ())
        ids = sorted({end for edge in edges for end in _ends(edge)})
        names = await self.checked(lambda: self._owned_names(ids))
        return await self.with_sources(edges, names)

    async def _owned_names(self, ids: list[str]) -> dict[str, str]:
        names = await self._tools.nodes.read_names(ids, self._owner)
        if names.keys() != set(ids):
            raise RetrievalOwnershipError(
                "The knowledge graph returned a record that is not part of your data."
            )
        return names


def _ends(edge: Edge) -> tuple[str, str]:
    return edge.source_id, edge.target_id
