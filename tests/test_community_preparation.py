"""The groups of a run are prepared once, survive an interruption and are never mixed up."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Any

import pytest
from _community_fakes import SCOPE
from _small_graph import SmallGraph, cooling_graph
from neo4j.exceptions import AuthError, ServiceUnavailable

from whitespace.agents._community_context import prepare_communities
from whitespace.agents._community_records import NoCommunities
from whitespace.agents._community_store import MemoryStore
from whitespace.retrieval_errors import (
    CheckpointIntegrityError,
    GroupingFailed,
    RetrievalFatalError,
    RetrievalOwnershipError,
)
from whitespace.tools.graph import _projection
from whitespace.tools.graph._communities import CommunityIndex
from whitespace.tools.graph._group_process import Groups


class Grouping:
    """Puts all entities in one group; ``during`` runs while it works."""

    def __init__(self, during: Callable[[], Any] | None = None) -> None:
        self._during = during
        self.runs = 0

    async def __call__(self, graph: Mapping[str, Mapping[str, int]], _seconds: float) -> Groups:
        self.runs += 1
        if self._during is not None:
            made = self._during()
            if asyncio.iscoroutine(made):
                await made
        return (tuple(sorted(graph)),)


class StoppingStore(MemoryStore):
    """Fails at the first write whose name starts with ``stop``, before or after it is made."""

    def __init__(self, stop: str, *, after: bool = False) -> None:
        super().__init__()
        self._stop: str | None = stop
        self._after = after

    async def create(self, name: str, text: str) -> bool:
        if self._stop is None or not name.startswith(self._stop):
            return await super().create(name, text)
        self._stop = None
        if self._after:
            await super().create(name, text)
        raise ConnectionError("storage is down")


async def _prepare(graph: SmallGraph, store: MemoryStore, group: Grouping, **values: Any) -> Any:
    return await prepare_communities(graph.tools(), SCOPE, store, group=group, **values)


async def test_the_real_process_groups_the_graph() -> None:
    index = await prepare_communities(cooling_graph().tools(), SCOPE, MemoryStore())

    assert isinstance(index, CommunityIndex)
    assert index.search("battery", [], limit=5)[0].community.label.startswith("Battery Pack")


async def test_a_second_attempt_takes_over_what_was_published() -> None:
    graph, store, group = cooling_graph(), MemoryStore(), Grouping()
    first = await _prepare(graph, store, group)
    graph.reads.clear()

    again = await _prepare(graph, store, group)

    assert again.fingerprint == first.fingerprint
    assert [m.community for m in again.search("heat", [], limit=5)] == [
        m.community for m in first.search("heat", [], limit=5)
    ]
    assert group.runs == 1 and graph.reads == []


@pytest.mark.parametrize(
    ("stop", "after", "runs"),
    [
        ("expiry", True, 1),
        ("input", True, 1),
        ("output", True, 2),
        ("grouping", False, 2),
        ("grouping", True, 1),
        ("manifest", False, 1),
        ("manifest", True, 1),
    ],
)
async def test_an_interrupted_attempt_is_continued(stop: str, after: bool, runs: int) -> None:
    graph, store, group = cooling_graph(), StoppingStore(stop, after=after), Grouping()
    with pytest.raises(ConnectionError):
        await _prepare(graph, store, group)

    index = await _prepare(graph, store, group)

    assert isinstance(index, CommunityIndex)
    assert group.runs == runs


async def test_a_graph_that_changed_since_the_first_attempt_is_not_grouped() -> None:
    graph, store, group = cooling_graph(), StoppingStore("input", after=True), Grouping()
    with pytest.raises(ConnectionError):
        await _prepare(graph, store, group)
    graph.entity("new", "Late arrival")

    assert await _prepare(graph, store, group) == NoCommunities("input_changed")
    assert group.runs == 0


async def test_a_graph_that_changes_during_the_grouping_is_withheld_for_good() -> None:
    graph, store = cooling_graph(), MemoryStore()
    group = Grouping(lambda: graph.entity("new", "Late arrival"))

    assert await _prepare(graph, store, group) == NoCommunities("input_changed")
    assert await _prepare(graph, store, group) == NoCommunities("input_changed")
    assert group.runs == 1


async def test_two_attempts_at_once_share_one_copy_and_one_result() -> None:
    graph, store = cooling_graph(), MemoryStore()
    both = asyncio.Barrier(2)
    group = Grouping(both.wait)

    first, second = await asyncio.gather(
        _prepare(graph, store, group), _prepare(graph, store, group)
    )

    assert group.runs == 2
    assert first.fingerprint == second.fingerprint
    assert first.search("heat", [], limit=1)[0].community.id == (
        second.search("heat", [], limit=1)[0].community.id
    )


async def test_the_result_of_the_first_publisher_counts() -> None:
    graph, store = cooling_graph(), MemoryStore()
    published = asyncio.Event()

    async def slow() -> None:
        await published.wait()

    late = asyncio.create_task(_prepare(graph, store, Grouping(slow)))
    while await store.load("input") is None:
        await asyncio.sleep(0.01)
    failing = Grouping(lambda: _raise(GroupingFailed("worker_failed")))
    assert await _prepare(graph, store, failing) == NoCommunities("worker_failed")
    published.set()

    assert await late == NoCommunities("worker_failed")


def _raise(error: Exception) -> None:
    raise error


@pytest.mark.parametrize("reason", ["worker_failed", "iteration_limit"])
async def test_a_failed_grouping_leaves_the_run_without_groups(reason: Any) -> None:
    group = Grouping(lambda: _raise(GroupingFailed(reason)))

    assert await _prepare(cooling_graph(), MemoryStore(), group) == NoCommunities(reason)


async def test_a_graph_over_the_limit_is_not_grouped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "whitespace.tools.graph_tools.ProjectionLimits",
        lambda: _projection.ProjectionLimits(entities=2),
    )
    group = Grouping()

    result = await _prepare(cooling_graph(), MemoryStore(), group)

    assert result == NoCommunities("projection_limit") and group.runs == 0


async def test_a_graph_that_cannot_be_read_leaves_the_run_without_groups() -> None:
    graph = cooling_graph()
    graph.error = ServiceUnavailable("down")

    assert await _prepare(graph, MemoryStore(), Grouping()) == NoCommunities("read_failed")


async def test_slow_grouping_stops_before_the_time_for_publishing() -> None:
    async def slow() -> None:
        await asyncio.sleep(30)

    loop = asyncio.get_running_loop()
    started = loop.time()

    result = await _prepare(cooling_graph(), MemoryStore(), Grouping(slow), seconds=5.5)

    assert result == NoCommunities("deadline")
    assert loop.time() - started < 5


async def test_the_time_runs_from_the_first_attempt() -> None:
    now = [1000.0]
    graph, store, group = cooling_graph(), StoppingStore("input"), Grouping()
    with pytest.raises(ConnectionError):
        await _prepare(graph, store, group, clock=lambda: now[0])
    now[0] += 71.0
    graph.reads.clear()

    result = await _prepare(graph, store, group, clock=lambda: now[0])

    assert result == NoCommunities("deadline")
    assert graph.reads == [] and group.runs == 0


@pytest.mark.parametrize("name", ["manifest", "input", "output-"])
@pytest.mark.parametrize("damage", ["", "{}", "other run"])
async def test_damaged_or_foreign_saved_data_is_fatal(name: str, damage: str) -> None:
    graph, store = cooling_graph(), MemoryStore()
    await _prepare(graph, store, Grouping())
    key = next(k for k in store._texts if k.startswith(name))
    if damage == "other run":
        damage = store._texts[key].replace('"job":"job-1"', '"job":"job-2"')
        assert damage != store._texts[key]
    store._texts[key] = damage

    with pytest.raises(CheckpointIntegrityError):
        await _prepare(graph, store, Grouping())


async def test_a_missing_part_of_a_published_result_is_fatal() -> None:
    graph, store = cooling_graph(), MemoryStore()
    await _prepare(graph, store, Grouping())
    del store._texts["input"]

    with pytest.raises(CheckpointIntegrityError):
        await _prepare(graph, store, Grouping())


async def test_a_refused_login_and_a_foreign_link_end_the_run() -> None:
    refused, forged = cooling_graph(), cooling_graph()
    refused.error = AuthError("no")
    forged.fact("f-forged", "tim", "theirs", "Forged link.")

    with pytest.raises(RetrievalFatalError):
        await _prepare(refused, MemoryStore(), Grouping())
    with pytest.raises(RetrievalOwnershipError):
        await _prepare(forged, MemoryStore(), Grouping())
