"""The first graph search for each selected need.

Every usable need is searched for before any idea is written. A search ends as facts found,
nothing found, failed or timed out, and that outcome is kept. The work goes in batches whose
progress is saved, so a stopped run continues where it was.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections import Counter
from collections.abc import Callable, Coroutine, Iterable
from typing import Any, Protocol, TypeVar

from whitespace.agents._ideation_briefs import NeedBrief, SearchPlan, build_briefs
from whitespace.agents._ideation_evidence import (
    CompletedRetrieval,
    EvidenceSoFar,
    PreparedIdeation,
    assemble,
    fold,
    nothing_searched,
    verify,
)
from whitespace.agents._ideation_results import BriefResult, fit_result
from whitespace.agents._ideation_search import BriefSearch
from whitespace.agents._ideation_search import RetrievalLimits as RetrievalLimits
from whitespace.retrieval_errors import CheckpointIntegrityError, RetrievalStalledError
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.tools.graph_tools import GraphTools

logger = logging.getLogger(__name__)

T = TypeVar("T")


class RetrievalProgress(Protocol):
    """The saved progress of one run. A save returns what is kept, which is the first write."""

    async def committed(self, start: int) -> EvidenceSoFar | None: ...

    async def result(self, index: int) -> BriefResult | None: ...

    async def save_result(self, index: int, result: BriefResult) -> BriefResult: ...

    async def commit(self, start: int, evidence: EvidenceSoFar) -> EvidenceSoFar: ...


class MemoryProgress:
    """Progress that lasts as long as the process."""

    def __init__(self) -> None:
        self._results: dict[int, BriefResult] = {}
        self._committed: dict[int, EvidenceSoFar] = {}

    async def committed(self, start: int) -> EvidenceSoFar | None:
        return self._committed.get(start)

    async def result(self, index: int) -> BriefResult | None:
        return self._results.get(index)

    async def save_result(self, index: int, result: BriefResult) -> BriefResult:
        return self._results.setdefault(index, result)

    async def commit(self, start: int, evidence: EvidenceSoFar) -> EvidenceSoFar:
        return self._committed.setdefault(start, evidence)

    @property
    def saved_count(self) -> int:
        return len(self._results)


class IdeationRetrieval:
    """Searches one owner's graph for the needs that the user selected."""

    def __init__(
        self, tools: GraphTools, owner: str, limits: RetrievalLimits | None = None
    ) -> None:
        self._limits = limits or RetrievalLimits()
        self._search = BriefSearch(tools, owner, self._limits)

    def prepare(self, needs: list[UnmetNeed], profile: ProfessionalProfile) -> SearchPlan:
        return build_briefs(needs, profile)

    def assemble(self, completed: CompletedRetrieval, negatives: str) -> PreparedIdeation:
        return assemble(completed, negatives)

    async def collect(
        self, needs: list[UnmetNeed], profile: ProfessionalProfile
    ) -> CompletedRetrieval:
        """Search for every need, batch after batch, with progress in memory.

        A graph that lets no more searches start ends the run, so that no need is left out.
        """
        plan = self.prepare(needs, profile)
        evidence, progress = nothing_searched(plan), MemoryProgress()
        while not evidence.done:
            saved_before = progress.saved_count
            after = await self.search_batch(plan, evidence, progress, lambda: math.inf)
            if after.next == evidence.next and progress.saved_count == saved_before:
                raise RetrievalStalledError(open_searches=after.total - after.next, of=after.total)
            evidence = after
        return CompletedRetrieval(plan, evidence)

    async def search_batch(
        self,
        plan: SearchPlan,
        before: EvidenceSoFar,
        progress: RetrievalProgress,
        remaining: Callable[[], float],
    ) -> EvidenceSoFar:
        """Search for the next needs after ``before`` and commit those without a gap.

        A saved result is used instead of a new search. ``before`` is returned, and nothing
        committed, when the search for the first of them could not start.
        """
        start = before.next
        saved = await progress.committed(start)
        if saved is None:
            gate = asyncio.Semaphore(self._limits.parallel)
            indexes = range(start, min(start + self._limits.batch, len(plan.briefs)))
            results = await _all_or_none(
                self._result(plan.briefs[index], index, gate, progress, remaining)
                for index in indexes
            )
            after = before
            for result in results:
                if result is None:
                    break
                after = fold(plan, after, result)
            if after.next == start:
                return before
            saved = await progress.commit(start, after)
        if verify(plan, saved).next <= start:
            raise CheckpointIntegrityError("The saved search progress does not match this run.")
        counts = Counter(outcome.status for outcome in saved.outcomes)
        logger.info("Searched for %d of %d needs: %s", saved.next, saved.total, dict(counts))
        return saved

    async def _result(
        self,
        brief: NeedBrief,
        index: int,
        gate: asyncio.Semaphore,
        progress: RetrievalProgress,
        remaining: Callable[[], float],
    ) -> BriefResult | None:
        """The kept result of one brief; ``None`` when its search could not start."""
        async with gate:
            result = await progress.result(index)
            if result is None:
                found = await self._search.run(brief, remaining)
                if found is None:
                    return None
                result = await progress.save_result(index, fit_result(found))
            return result


async def _all_or_none(work: Iterable[Coroutine[Any, Any, T]]) -> list[T]:
    """Every result in order; the first error stops the others and is raised."""
    tasks = [asyncio.create_task(item) for item in work]
    try:
        return await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
