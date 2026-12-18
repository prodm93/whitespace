"""The graph build adds each item once, whatever cut an earlier attempt, in both build modes."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from _graph_build_fakes import Graph, agent, documents
from _runtime_helpers import record_waits

from whitespace.agents._graph_build_units import GraphRecoveryTimeout
from whitespace.agents._graph_items import item_tag
from whitespace.schemas.ontology import OntologyDefinition

_ONTOLOGY = OntologyDefinition()


@pytest.fixture(autouse=True)
def _no_retry_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    record_waits(monkeypatch)


async def test_a_slice_builds_only_its_items_in_order_each_named_with_its_tag() -> None:
    graph = Graph()
    build, graphiti, _ = agent(graph)

    result = await build.run([], _ONTOLOGY, documents(5), run_id="run-1", start=1, stop=4)

    assert graphiti.single_names == [f"Finding {i} #ws:{item_tag('run-1', i)}" for i in (1, 2, 3)]
    assert (result.documents_processed, result.pending) == (3, [])


async def test_two_files_with_one_name_and_one_item_of_two_runs_get_different_tags(
    tmp_path: Path,
) -> None:
    paths = []
    for folder in ("a", "b"):
        (tmp_path / folder).mkdir()
        path = tmp_path / folder / "cv.txt"
        path.write_text(f"cv in {folder}")
        paths.append(str(path))
    graph = Graph()
    build, graphiti, _ = agent(graph)

    await build.run(paths, _ONTOLOGY, [], run_id="run-1")
    await build.run(paths[:1], _ONTOLOGY, [], run_id="run-2")

    tags = [name.split("#ws:")[1] for name in graphiti.single_names]
    assert len(set(tags)) == 3


@pytest.mark.protects("interrupted-build-item-added-once")
async def test_an_add_cut_before_its_write_is_added_once_when_the_slice_runs_again() -> None:
    graph = Graph()
    build, graphiti, _ = agent(graph)
    graphiti.faults = ["before", "before", "before"]

    first = await build.run([], _ONTOLOGY, documents(1), run_id="r", start=0, stop=1)
    second = await build.run([], _ONTOLOGY, documents(1), run_id="r", start=0, stop=1)

    assert first.documents_failed == 1
    assert second.documents_processed == 1
    assert len(graph.holding("Finding 0")) == 1


@pytest.mark.protects("interrupted-build-item-added-once")
async def test_an_add_whose_answer_was_lost_is_not_added_again() -> None:
    graph = Graph()
    build, graphiti, _ = agent(graph)
    graphiti.faults = ["after"]

    first = await build.run([], _ONTOLOGY, documents(1), run_id="r", start=0, stop=1)
    again = await build.run([], _ONTOLOGY, documents(1), run_id="r", start=0, stop=1)

    assert (first.documents_processed, first.documents_failed) == (1, 0)
    assert again.documents_processed == 1
    assert len(graphiti.single_names) == 1
    assert len(graph.holding("Finding 0")) == 1


async def test_an_item_past_its_box_not_in_the_graph_fails_and_the_next_one_is_built() -> None:
    graph = Graph()
    build, graphiti, _ = agent(graph, item_seconds=0.05, grace=0.05)
    graphiti.faults = ["slow"]

    result = await build.run([], _ONTOLOGY, documents(2), run_id="r")

    assert (result.documents_processed, result.documents_failed) == (1, 1)
    assert result.failed_files == ["s0"]
    assert graph.holding("Finding 1")


async def test_an_item_past_its_box_that_is_in_the_graph_counts_as_processed() -> None:
    graph = Graph()
    build, graphiti, _ = agent(graph, item_seconds=0.05, grace=0.05)
    graphiti.faults = ["hang"]

    result = await build.run([], _ONTOLOGY, documents(1), run_id="r")

    assert (result.documents_processed, result.documents_failed) == (1, 0)
    assert len(graph.holding("Finding 0")) == 1


async def test_a_slow_graph_read_fails_the_call_in_bounded_time_and_adds_nothing() -> None:
    graph = Graph()
    build, graphiti, episodes = agent(graph, item_seconds=0.05, recovery_seconds=0.05, grace=0.05)
    episodes.delay = 5.0
    started = time.monotonic()

    with pytest.raises(GraphRecoveryTimeout):
        await build.run([], _ONTOLOGY, documents(1), run_id="r")

    assert time.monotonic() - started < 0.5
    assert graphiti.single_names == []


async def test_with_seconds_below_the_item_limit_the_item_ends_within_the_seconds() -> None:
    graph = Graph()
    build, graphiti, _ = agent(graph, item_seconds=600.0, recovery_seconds=0.05, grace=0.05)
    graphiti.faults = ["slow"]
    started = time.monotonic()

    result = await build.run([], _ONTOLOGY, documents(1), run_id="r", seconds=0.5)

    assert result.documents_failed == 1
    assert time.monotonic() - started < 0.5


async def test_a_graph_read_that_raises_fails_the_call() -> None:
    graph = Graph()
    build, graphiti, episodes = agent(graph)
    episodes.error = RuntimeError("query failed")

    with pytest.raises(RuntimeError, match="query failed"):
        await build.run([], _ONTOLOGY, documents(1), run_id="r")

    assert graphiti.single_names == []


async def test_a_graph_read_that_fails_once_fails_the_call_and_drops_no_item() -> None:
    graph = Graph()
    build, graphiti, episodes = agent(graph)
    episodes.fail_once = RuntimeError("read failed once")

    with pytest.raises(RuntimeError, match="read failed once"):
        await build.run([], _ONTOLOGY, documents(1), run_id="r")

    assert graphiti.single_names == []
