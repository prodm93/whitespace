"""What the first searches must never do: show an unchecked fact, or read more at once."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable

import pytest
from _ideation_evidence_helpers import need
from _ideation_retrieval_fakes import ScriptedGraph, edge

from whitespace.agents._ideation_evidence import nothing_searched
from whitespace.agents._ideation_retrieval import IdeationRetrieval, MemoryProgress
from whitespace.retrieval_errors import CouncilReadError, RetrievalStalledError
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.profile import ProfessionalProfile

_PROFILE = ProfessionalProfile()


def _needs(count: int) -> list[UnmetNeed]:
    return [need(f"need-{n:02d}.") for n in range(count)]


async def _text(retrieval: IdeationRetrieval, needs: list[UnmetNeed]) -> str:
    return retrieval.assemble(await retrieval.collect(needs, _PROFILE), "").text


def _until(done: asyncio.Event) -> Callable[[str], Awaitable[None]]:
    """A search that goes on after it is cancelled, until ``done``."""

    async def before(_query: str) -> None:
        while not done.is_set():
            try:
                await done.wait()
            except asyncio.CancelledError:
                continue

    return before


@pytest.mark.parametrize(
    ("problem", "outcome"),
    [
        (CouncilReadError("x"), "Search failed, so nothing is known: 1"),
        (TimeoutError(), "Search timed out, so nothing is known: 1"),
        (None, "Search timed out, so nothing is known: 1"),
    ],
)
async def test_a_fact_is_not_shown_when_the_owner_of_its_ends_cannot_be_checked(
    problem: Exception | None, outcome: str
) -> None:
    graph = ScriptedGraph({"A": [edge("a", "e1")]})
    graph.unknown_nodes = {"a-to"}
    graph.name_error = problem
    graph.name_delay = 0.0 if problem else 5.0

    text = await _text(graph.retrieval(brief_seconds=0.2, grace=0.05), [need("A")])

    assert "fact a" not in text and "a-to" not in text
    assert outcome in text
    assert graph.source_reads == []


async def test_a_graph_that_stopped_answering_ends_the_run_with_the_other_needs_open() -> None:
    done = asyncio.Event()
    graph = ScriptedGraph(before=_until(done))
    retrieval = graph.retrieval(brief_seconds=0.1, grace=0.02, dispatch_floor=0.01)

    with pytest.raises(RetrievalStalledError) as stopped:
        await asyncio.wait_for(_text(retrieval, _needs(8)), 3)

    assert str(stopped.value) == (
        "The knowledge graph stopped answering, so 6 of the 8 searches for the selected gaps "
        "could not start. Check that the graph database can be reached, then try again. If this "
        "happens again, restart WhiteSpace."
    )
    assert graph.most_running == 2 and len(graph.queries) == 2
    done.set()


@pytest.mark.parametrize("allowance", [math.inf, 60.0])
async def test_a_search_that_never_started_has_no_outcome(allowance: float) -> None:
    done = asyncio.Event()
    graph = ScriptedGraph({"need": [edge("a")]}, before=_until(done))
    retrieval = graph.retrieval(brief_seconds=0.1, grace=0.02, dispatch_floor=0.01)
    plan, progress = graph.retrieval().prepare(_needs(4), _PROFILE), MemoryProgress()
    start = nothing_searched(plan)

    after = await retrieval.search_batch(plan, start, progress, lambda: allowance)

    assert [outcome.status for outcome in after.outcomes] == ["timed_out", "timed_out"]
    assert [await progress.result(index) is None for index in range(4)] == [
        False,
        False,
        True,
        True,
    ]
    assert await retrieval.search_batch(plan, after, progress, lambda: allowance) == after
    done.set()
    await asyncio.sleep(0.01)
    ended = await retrieval.search_batch(plan, after, progress, lambda: allowance)
    assert [outcome.status for outcome in ended.outcomes][2:] == ["hits", "hits"]


async def test_a_search_does_not_start_when_its_turn_comes_too_late() -> None:
    done, left = asyncio.Event(), [5.0]
    graph = ScriptedGraph(before=_until(done))
    retrieval = graph.retrieval(brief_seconds=0.1, grace=0.02)
    plan, progress = retrieval.prepare(_needs(4), _PROFILE), MemoryProgress()

    def free_the_place() -> None:
        left[0] = 0.9
        done.set()

    asyncio.get_running_loop().call_later(0.15, free_the_place)
    after = await retrieval.search_batch(plan, nothing_searched(plan), progress, lambda: left[0])

    assert after.next == 2 and len(graph.queries) == 2
    left[0] = 5.0
    assert (await retrieval.search_batch(plan, after, progress, lambda: left[0])).done


async def test_a_search_that_waited_for_its_turn_still_has_its_whole_time() -> None:
    first = asyncio.Event()

    async def before(query: str) -> None:
        if "need-02" in query:
            await asyncio.sleep(0.12)
        elif not first.is_set():
            await _until(first)(query)

    graph = ScriptedGraph({"need-02": [edge("a")]}, before=before)
    retrieval = graph.retrieval(brief_seconds=0.2, grace=0.02, dispatch_floor=0.01)
    asyncio.get_running_loop().call_later(0.33, first.set)

    text = await _text(retrieval, _needs(3))

    assert "Facts found: 3" in text


async def test_searches_go_on_when_a_read_that_was_left_behind_ends() -> None:
    done = asyncio.Event()
    graph = ScriptedGraph({"need": [edge("a")]}, before=_until(done))
    retrieval = graph.retrieval(brief_seconds=0.1, grace=0.02)
    assert "Search timed out, so nothing is known: 1-2" in await _text(retrieval, _needs(2))
    asyncio.get_running_loop().call_later(0.03, done.set)

    text = await _text(retrieval, _needs(4))

    assert "Facts found: 1-4" in text
    assert graph.most_running == 2 and graph.running == 0


async def test_a_need_that_got_no_turn_in_a_short_slice_stays_open() -> None:
    done = asyncio.Event()
    graph = ScriptedGraph(before=_until(done))
    retrieval, progress = graph.retrieval(brief_seconds=2.0, grace=0.02), MemoryProgress()
    plan = retrieval.prepare(_needs(3), _PROFILE)

    after = await retrieval.search_batch(plan, nothing_searched(plan), progress, lambda: 1.1)

    assert after.next == 2 and len(graph.queries) == 2
    done.set()
    assert (await retrieval.search_batch(plan, after, progress, lambda: math.inf)).done


async def test_a_stopped_caller_leaves_the_place_of_a_read_that_goes_on() -> None:
    done = asyncio.Event()
    graph = ScriptedGraph(before=_until(done))
    retrieval = graph.retrieval(brief_seconds=0.1, grace=0.02)
    first = asyncio.create_task(_text(retrieval, _needs(2)))
    while graph.running < 2:
        await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    with pytest.raises(RetrievalStalledError):
        await _text(retrieval, _needs(2))

    assert graph.most_running == 2
    done.set()


async def test_a_local_run_continues_when_later_needs_in_a_batch_succeed() -> None:
    done = asyncio.Event()
    graph = ScriptedGraph({"need": [edge("a")]}, before=_until(done))
    retrieval = graph.retrieval(brief_seconds=0.1, grace=0.02, dispatch_floor=0.01)
    first = asyncio.create_task(_text(retrieval, _needs(2)))
    while graph.running < 2:
        await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    asyncio.get_running_loop().call_later(0.11, done.set)
    text = await asyncio.wait_for(_text(retrieval, _needs(4)), 3)

    assert "Facts found: 1-4" in text
    assert graph.most_running == 2 and graph.running == 0


async def test_a_local_run_still_stops_if_graph_stalls_after_partial_batch_progress() -> None:
    first_release, second_stuck = asyncio.Event(), asyncio.Event()
    calls = 0

    async def before(_query: str) -> None:
        nonlocal calls
        calls += 1
        if calls <= 2:
            await _until(first_release)(_query)
        elif calls >= 5:
            await _until(second_stuck)(_query)

    graph = ScriptedGraph({"need": [edge("a")]}, before=before)
    retrieval = graph.retrieval(brief_seconds=0.1, grace=0.02, dispatch_floor=0.01)
    first = asyncio.create_task(_text(retrieval, _needs(2)))
    while graph.running < 2:
        await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    asyncio.get_running_loop().call_later(0.11, first_release.set)
    try:
        with pytest.raises(RetrievalStalledError):
            await asyncio.wait_for(_text(retrieval, _needs(6)), 3)
    finally:
        second_stuck.set()
