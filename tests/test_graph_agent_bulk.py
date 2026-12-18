"""The bulk build adds a group in one call, and an item of a cut group is added once."""

from __future__ import annotations

import pytest
from _graph_build_fakes import Graph, agent, documents
from _runtime_helpers import record_waits

from whitespace.agents._graph_items import item_tag
from whitespace.schemas.ontology import OntologyDefinition

_ONTOLOGY = OntologyDefinition()


@pytest.fixture(autouse=True)
def _no_retry_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    record_waits(monkeypatch)


async def test_size_5_makes_one_bulk_add_for_each_group_of_5() -> None:
    graph = Graph()
    build, graphiti, _ = agent(graph, bulk=5)

    result = await build.run([], _ONTOLOGY, documents(10), run_id="r")

    assert [len(names) for names in graphiti.bulk_names] == [5, 5]
    assert graphiti.single_names == []
    assert result.documents_processed == 10


async def test_every_bulk_call_carries_one_mark_and_two_calls_carry_two() -> None:
    graph = Graph()
    build, graphiti, _ = agent(graph, bulk=5)

    await build.run([], _ONTOLOGY, documents(10), run_id="r")

    marks = [{name.rsplit(":", 1)[1] for name in names} for names in graphiti.bulk_names]
    assert [len(mark) for mark in marks] == [1, 1]
    assert marks[0] != marks[1]


@pytest.mark.protects("interrupted-build-item-added-once")
async def test_a_bulk_cut_after_its_first_write_leaves_five_pending_and_no_bare_node() -> None:
    graph = Graph()
    build, graphiti, _ = agent(graph, bulk=5)
    graphiti.faults = ["first"]

    result = await build.run([], _ONTOLOGY, documents(5), run_id="r", start=0, stop=5)
    again = await build.run([], _ONTOLOGY, documents(5), run_id="r", start=0, stop=5)

    assert (result.documents_processed, result.pending) == (0, [0, 1, 2, 3, 4])
    assert again.documents_processed == 5
    assert sorted(graph.names()) == sorted(graphiti.bulk_names[1])


@pytest.mark.protects("interrupted-build-item-added-once")
async def test_a_bulk_cut_after_its_second_write_is_complete_and_not_added_again() -> None:
    graph = Graph()
    build, graphiti, _ = agent(graph, bulk=5)
    graphiti.faults = ["after"]

    result = await build.run([], _ONTOLOGY, documents(5), run_id="r", start=0, stop=5)
    again = await build.run([], _ONTOLOGY, documents(5), run_id="r", start=0, stop=5)

    assert (result.documents_processed, result.pending) == (5, [])
    assert again.documents_processed == 5
    assert len(graphiti.bulk_names) == 1


async def test_a_failed_bulk_with_no_stop_adds_its_items_one_at_a_time() -> None:
    graph = Graph()
    build, graphiti, _ = agent(graph, bulk=5)
    graphiti.bad_names = {"Finding 3"}

    result = await build.run([], _ONTOLOGY, documents(5), run_id="r")

    assert (result.documents_processed, result.documents_failed) == (4, 1)
    assert result.failed_files == ["s3"]
    assert len(set(graphiti.single_names)) == 5


@pytest.mark.protects("interrupted-build-item-added-once")
async def test_a_mixed_group_adds_only_the_items_that_are_not_complete() -> None:
    graph = Graph()
    build, graphiti, _ = agent(graph, bulk=5)
    graph.write(f"Finding 2 #ws:{item_tag('r', 2)}", linked=True)
    for index in (0, 1, 3, 4):
        graph.write(f"Finding {index} #ws:{item_tag('r', index)}:deadbeef", linked=False)
    graphiti.faults = ["first"]

    result = await build.run([], _ONTOLOGY, documents(5), run_id="r", start=0, stop=5)

    assert [name.split(" #ws:")[0] for name in graphiti.bulk_names[0]] == [
        "Finding 0",
        "Finding 1",
        "Finding 3",
        "Finding 4",
    ]
    assert "deadbeef" not in graphiti.bulk_names[0][0]
    assert (result.documents_processed, result.pending) == (1, [0, 1, 3, 4])
    assert graph.names() == [f"Finding 2 #ws:{item_tag('r', 2)}"]
