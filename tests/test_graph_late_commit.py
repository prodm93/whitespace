"""Late graph writes surviving cancellation grace must not leave duplicate episodes."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from _graph_build_fakes import FakeEpisodes, Graph, documents

from whitespace.agents._graph_items import item_tag
from whitespace.agents.graph_agent import GraphAgent
from whitespace.config import Config
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.tools.document_loader import DocumentLoader


class _DelayedGraphiti:
    """Controlled Graphiti double whose first write survives cancellation and commits late."""

    def __init__(self, graph: Graph, *, reraise_cancel: bool = False) -> None:
        self.graphiti = self
        self.graph = graph
        self.reraise_cancel = reraise_cancel
        self.release = asyncio.Event()
        self.late_done = asyncio.Event()
        self._delay_next_single = False
        self._delay_next_bulk = False

    def delay_next_single(self) -> None:
        self._delay_next_single = True

    def delay_next_bulk(self) -> None:
        self._delay_next_bulk = True

    async def add_episode(self, **kwargs: Any) -> None:
        name = kwargs["name"]
        if self._delay_next_single:
            self._delay_next_single = False
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                await self.release.wait()
                self.graph.write(name, linked=True)
                self.late_done.set()
                if self.reraise_cancel:
                    raise
                return
        self.graph.write(name, linked=True)

    async def add_episode_bulk(self, bulk_episodes: list[Any], **_kwargs: Any) -> None:
        names = [episode.name for episode in bulk_episodes]
        if self._delay_next_bulk:
            self._delay_next_bulk = False
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                await self.release.wait()
                for name in names:
                    self.graph.write(name, linked=True)
                self.late_done.set()
                if self.reraise_cancel:
                    raise
                return
        for name in names:
            self.graph.write(name, linked=True)


def _make_agent(
    graph: Graph, *, bulk: int = 0, reraise_cancel: bool = False
) -> tuple[GraphAgent, _DelayedGraphiti]:
    config = Config(  # type: ignore[call-arg]
        _env_file=None,
        openrouter_api_key="",
        graph_build_bulk_size=bulk,
        graph_item_seconds=0.03,
    )
    graphiti = _DelayedGraphiti(graph, reraise_cancel=reraise_cancel)
    episodes = FakeEpisodes(graph)
    built = GraphAgent(
        config,
        graphiti,  # type: ignore[arg-type]
        DocumentLoader(),
        episodes,  # type: ignore[arg-type]
        recovery_seconds=1.0,
        grace=0.02,
    )
    return built, graphiti


@pytest.mark.parametrize("reraise_cancel", [False, True])
async def test_late_single_commit_after_retry_leaves_exactly_one_episode(
    reraise_cancel: bool,
) -> None:
    graph = Graph()
    built, graphiti = _make_agent(graph, bulk=0, reraise_cancel=reraise_cancel)
    docs = documents(1)
    ontology = OntologyDefinition()

    graphiti.delay_next_single()
    first = await built.run([], ontology, docs, run_id="run-late-single")
    assert first.documents_failed == 1

    # Retry the same unacknowledged run and item index.
    second = await built.run([], ontology, docs, run_id="run-late-single")
    assert second.documents_processed == 1

    # Release the delayed writer from attempt 1.
    graphiti.release.set()
    await asyncio.wait_for(graphiti.late_done.wait(), timeout=2.0)
    await asyncio.sleep(0.05)

    tag = item_tag("run-late-single", 0)
    assert len(graph.holding(tag)) == 1


@pytest.mark.parametrize("reraise_cancel", [False, True])
async def test_late_bulk_commit_after_single_fallback_leaves_one_episode_per_item(
    reraise_cancel: bool,
) -> None:
    graph = Graph()
    built, graphiti = _make_agent(graph, bulk=2, reraise_cancel=reraise_cancel)
    docs = documents(2)
    ontology = OntologyDefinition()

    graphiti.delay_next_bulk()
    result = await built.run([], ontology, docs, run_id="run-late-bulk")
    assert result.documents_processed == 2

    # Release the delayed bulk writer after single fallback already succeeded.
    graphiti.release.set()
    await asyncio.wait_for(graphiti.late_done.wait(), timeout=2.0)
    await asyncio.sleep(0.05)

    tag0 = item_tag("run-late-bulk", 0)
    tag1 = item_tag("run-late-bulk", 1)
    assert len(graph.holding(tag0)) == 1
    assert len(graph.holding(tag1)) == 1
    assert len(graph.episodes) == 2


async def test_single_and_bulk_writes_never_supply_fresh_uuid_and_clean_cross_container_dups() -> (
    None
):
    graph = Graph()
    seen_uuids: list[Any] = []

    class _FreshGraphiti:
        def __init__(self) -> None:
            self.graphiti = self

        async def add_episode(self, **kwargs: Any) -> None:
            seen_uuids.append(kwargs.get("uuid"))
            graph.write(kwargs["name"], linked=True)

        async def add_episode_bulk(self, *_a: Any, **_kw: Any) -> None:
            raise AssertionError("unused")

    config = Config(  # type: ignore[call-arg]
        _env_file=None, openrouter_api_key="", graph_build_bulk_size=0, graph_item_seconds=10.0
    )
    docs = documents(1)
    ontology = OntologyDefinition()
    for _ in range(2):
        built = GraphAgent(
            config,
            _FreshGraphiti(),  # type: ignore[arg-type]
            DocumentLoader(),
            FakeEpisodes(Graph()),  # simulates two containers racing before visibility
        )
        await built.run([], ontology, docs, run_id="run-cross-container")

    assert seen_uuids == [None, None]
    assert len(graph.episodes) == 2

    cleaner = GraphAgent(
        config,
        _FreshGraphiti(),  # type: ignore[arg-type]
        DocumentLoader(),
        FakeEpisodes(graph),
    )
    await cleaner.clean_run_duplicates("run-cross-container", 1)
    assert len(graph.episodes) == 1
