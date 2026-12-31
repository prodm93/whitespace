"""One need's search of the graph: its facts, then their names and sources, in a fixed time."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, TypeVar

from whitespace.agents._evidence_build import in_turns, record_of, source_of
from whitespace.agents._graph_evidence import EXCERPT_CHARS
from whitespace.agents._ideation_briefs import NeedBrief
from whitespace.agents._ideation_results import BriefResult
from whitespace.domain import Edge
from whitespace.retrieval_errors import CouncilReadError, RetrievalOwnershipError
from whitespace.timebox import TimeBoxExceeded, on_time
from whitespace.tools.graph.episodes import SourceText
from whitespace.tools.graph_tools import GraphTools

logger = logging.getLogger(__name__)

T = TypeVar("T")

_READ_PROBLEMS = (CouncilReadError, TimeBoxExceeded, TimeoutError)


@dataclass(frozen=True, slots=True)
class RetrievalLimits:
    """Provisional sizes. ``brief_seconds`` includes the ``grace`` a stopped read gets to end."""

    batch: int = 4
    parallel: int = 2
    facts: int = 12
    sources: int = 8
    brief_seconds: float = 15.0
    dispatch_floor: float = 1.0
    grace: float = 0.5


class BriefSearch:
    """Searches one owner's graph; a refused access or a foreign record is raised.

    At most ``limits.parallel`` reads run at once. A read that goes on after it was stopped
    keeps its place until it ends.
    """

    def __init__(self, tools: GraphTools, owner: str, limits: RetrievalLimits) -> None:
        self._tools = tools
        self._owner = owner
        self._limits = limits
        self._places = asyncio.Semaphore(limits.parallel)

    async def run(self, brief: NeedBrief, remaining: Callable[[], float]) -> BriefResult | None:
        """How the search ended, with the facts, their names and the start of their sources.

        ``None`` when it never started: no place came free in time, or ``remaining`` left too
        little time for it. A fact counts only when both its ends are known to belong to the
        owner.
        """
        allowance = await self._place_to_start(remaining)
        if allowance is None:
            return None
        ends = time.monotonic() + min(self._limits.brief_seconds, allowance)
        try:
            edges = await self._read_in_place(
                ends,
                self._tools.edges.search_facts(brief.query, self._owner, limit=self._limits.facts),
            )
            names = await self._endpoint_names(edges, ends) if edges else {}
        except CouncilReadError:
            return BriefResult(brief=brief.identity, status="failed")
        except (TimeBoxExceeded, TimeoutError):
            return BriefResult(brief=brief.identity, status="timed_out")
        if not edges:
            return BriefResult(brief=brief.identity, status="empty")
        wanted = in_turns((e.properties.get("episodes", ()) for e in edges), self._limits.sources)
        texts: dict[str, SourceText] | None = None
        try:
            texts = await self._sources(wanted, ends)
        except _READ_PROBLEMS as error:
            logger.warning("Facts are kept without their sources (%s)", type(error).__name__)
        return BriefResult(
            brief=brief.identity,
            status="hits",
            found=len(edges),
            source_incomplete=texts is None,
            records=tuple(record_of(edge, names, wanted) for edge in edges),
            sources=tuple(source_of(source_id, texts) for source_id in wanted),
        )

    async def _place_to_start(self, remaining: Callable[[], float]) -> float | None:
        """Take a place for a new search and give the time that is left then, if it is enough."""
        floor = self._limits.dispatch_floor
        try:
            async with asyncio.timeout(min(self._limits.brief_seconds, remaining() - floor)):
                await self._places.acquire()
        except TimeoutError:
            return None
        allowance = remaining()
        if allowance >= floor:
            return allowance
        self._places.release()
        return None

    async def _endpoint_names(self, edges: list[Edge], ends: float) -> dict[str, str]:
        """The names of both ends of each fact, which must belong to the owner."""
        ids = list(dict.fromkeys(i for edge in edges for i in (edge.source_id, edge.target_id)))
        names = await self._read(ends, lambda: self._tools.nodes.read_names(ids, self._owner))
        if any(i not in names for i in ids):
            raise RetrievalOwnershipError(
                "The knowledge graph returned a record that is not part of your data."
            )
        return names

    async def _sources(self, wanted: list[str], ends: float) -> dict[str, SourceText]:
        if not wanted:
            return {}
        return await self._read(
            ends,
            lambda: self._tools.episodes.read_sources(wanted, self._owner, chars=EXCERPT_CHARS),
        )

    async def _read(self, ends: float, start: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """Wait for a place, then run one read until ``ends``."""
        async with asyncio.timeout(ends - self._limits.grace - time.monotonic()):
            await self._places.acquire()
        return await self._read_in_place(ends, start())

    async def _read_in_place(self, ends: float, work: Coroutine[Any, Any, T]) -> T:
        """Run one read, which has its place, until ``ends``; the result of a read that was
        stopped is refused."""
        read = asyncio.create_task(work)
        read.add_done_callback(lambda _: self._places.release())
        return await on_time(read, ends - self._limits.grace, grace=self._limits.grace)
