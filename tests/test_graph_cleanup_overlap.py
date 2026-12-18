"""Bulk completion and duplicate removal can overlap a paged sweep."""

import asyncio
from typing import Any

import pytest
from _graph_build_fakes import Graph, agent, documents

from whitespace.agents._graph_items import item_tag
from whitespace.schemas.ontology import OntologyDefinition


async def test_witness_arrives_after_first_page(monkeypatch: pytest.MonkeyPatch) -> None:
    graph = Graph()
    writer, graphiti, _ = agent(graph, bulk=3)
    cleaner, _, episodes = agent(graph)
    started, commit, committed, cleaned = (asyncio.Event() for _ in range(4))

    async def write(batch: list[Any], **_kw: Any) -> None:
        started.set()
        await commit.wait()
        for i, ep in enumerate(batch, 198):
            graph.write(ep.name, linked=i == 200, episode_uuid=str(i))
        committed.set()
        await cleaned.wait()

    read_page = episodes.tagged

    async def interleave(group_id: str, tags: list[str]) -> Any:
        page = await read_page(group_id, tags)
        if not commit.is_set():
            assert not page
            commit.set()
            await committed.wait()
        return page

    monkeypatch.setattr(graphiti, "add_episode_bulk", write)
    monkeypatch.setattr(episodes, "tagged", interleave)
    async with asyncio.timeout(5):
        task = asyncio.create_task(
            writer.run([], OntologyDefinition(), documents(201), run_id="r", start=198, stop=201)
        )
        await started.wait()
        graph.write(f"s #ws:{item_tag('r', 200)}", linked=True, episode_uuid="single")
        try:
            await cleaner.clean_run_duplicates("r", 201)
        finally:
            cleaned.set()
        result = await task
    assert result.documents_processed == 3 and not result.pending
    for _ in range(2):
        fresh, _, _ = agent(graph)
        await fresh.clean_run_duplicates("r", 201)
        assert set(graph.episodes) == {"198", "199", "single"}


async def test_proof_is_scoped_to_its_run() -> None:
    graph = Graph()
    for run in ("r", "other"):
        graph.write(f"d #ws:{item_tag(run, 0)}:11111111", linked=run == "r", episode_uuid=run)
    graph.write(f"s #ws:{item_tag('r', 0)}", linked=True, episode_uuid="single")
    cleaner, _, _ = agent(graph)
    await cleaner.clean_run_duplicates("other", 1)
    assert set(graph.episodes) == {"r", "single"}
    graph.write(f"d #ws:{item_tag('other', 0)}:11111111", linked=False, episode_uuid="other")
    await cleaner.clean_run_duplicates("r", 1)
    assert not graph.episodes["other"].get("confirmed")
    await cleaner.clean_run_duplicates("other", 1)
    assert set(graph.episodes) == {"single"}


@pytest.mark.parametrize("sizes", [(199, 3), (201,)])
async def test_stale_deletion_never_splits_an_attempt(
    monkeypatch: pytest.MonkeyPatch, sizes: tuple[int, ...]
) -> None:
    graph = Graph()
    cleaner, _, episodes = agent(graph)
    index = 0
    attempts = []
    for attempt, size in enumerate(sizes):
        ids = set()
        for _ in range(size):
            uuid = f"node-{index}"
            name = f"d #ws:{item_tag('r', index)}:{attempt:08x}"
            graph.write(name, linked=False, episode_uuid=uuid)
            ids.add(uuid)
            index += 1
        attempts.append(ids)

    original = episodes.delete_unlinked

    async def check(group_id: str, ids: list[str], tags: list[str]) -> int:
        for members in attempts:
            assert members.isdisjoint(ids) or members.issubset(ids)
        return await original(group_id, ids, tags)

    monkeypatch.setattr(episodes, "delete_unlinked", check)
    await cleaner.clean_run_duplicates("r", index)
    assert not graph.episodes
