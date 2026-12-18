"""Bulk normal-return confirmed-tag accounting and cross-page cleanup."""

from __future__ import annotations

from typing import Any

import pytest
from _graph_build_fakes import Graph, agent, documents

from whitespace.agents._graph_items import item_tag
from whitespace.schemas.ontology import OntologyDefinition


@pytest.mark.parametrize("stop", [None, 3])
@pytest.mark.parametrize("links", [0, 1, 3])
async def test_bulk_normal_return_counts_only_confirmed_tags_and_falls_back_when_unlinked(
    stop: int | None, links: int
) -> None:
    graph = Graph()
    built, graphiti, _ = agent(graph, bulk=3)

    async def _bulk(bulk_episodes: list[Any], **_kw: Any) -> None:
        for idx, ep in enumerate(bulk_episodes):
            graph.write(ep.name, linked=idx < links)

    graphiti.add_episode_bulk = _bulk  # type: ignore[method-assign]
    out = await built.run([], OntologyDefinition(), documents(3), run_id="r-c04", stop=stop)

    if links == 0 and stop == 3:
        assert out.documents_processed == 0
        assert out.pending == [0, 1, 2]
        assert len(graph.episodes) == 0
    else:
        assert out.documents_processed == 3
        assert out.pending == []
        assert len(graph.episodes) == 3


@pytest.mark.parametrize("linked_index", [198, 200, None])
async def test_clean_run_duplicates_resolves_bulk_attempt_across_200_tag_page_boundary(
    linked_index: int | None,
) -> None:
    graph = Graph()
    built, _, _ = agent(graph, bulk=3)
    for idx in range(198, 201):
        graph.write(f"doc #ws:{item_tag('r-c05', idx)}:deadbeef", linked=(idx == linked_index))

    await built.clean_run_duplicates("r-c05", 201)

    expected = 3 if linked_index is not None else 0
    assert len(graph.episodes) == expected


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("overlap", [False, True])
@pytest.mark.parametrize("partial", [False, True])
async def test_bulk_completion_survives_repeated_cleanup(
    reverse: bool, overlap: bool, partial: bool
) -> None:
    from whitespace.agents._graph_items import settle

    graph = Graph()
    attempts = [
        ("11111111", [(0, "1"), (1, "4")]),
        ("22222222", [(0, "3"), (200 if overlap else 1, "2")]),
    ]
    expected = {item_tag("r", i) for _, rows in attempts for i, _ in rows}
    for attempt, rows in attempts[::-1] if reverse else attempts:
        for i, key in rows:
            graph.write(f"d #ws:{item_tag('r', i)}:{attempt}", linked=i == 0, episode_uuid=key)
    if partial:
        built, _, _ = agent(graph)
        result = await built.run(
            [], OntologyDefinition(), documents(201), run_id="r", start=0, stop=1
        )
        assert result.documents_processed == 1
    survivors = set()
    for _ in range(2):
        built, _, _ = agent(graph, bulk=2)
        await built.clean_run_duplicates("r", 201)
        _, _, reader = agent(graph)
        rows_after = await reader.tagged("g", list(expected))
        assert settle(rows_after) == (expected, [])
        assert len(rows_after) == len(expected)
        if survivors:
            assert set(graph.episodes) == survivors
        survivors = set(graph.episodes)


async def test_partial_read_of_unlinked_sibling_keeps_complete_bulk_item() -> None:
    graph = Graph()
    for i in (0, 200):
        graph.write(f"d #ws:{item_tag('r', i)}:11111111", linked=i == 0, episode_uuid=str(i))
    built, _, _ = agent(graph)
    result = await built.run(
        [], OntologyDefinition(), documents(201), run_id="r", start=200, stop=201
    )
    assert result.documents_processed == 1
    assert set(graph.episodes) == {"0", "200"}


async def test_interrupted_confirmation_keeps_witness_until_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    graph = Graph()
    graph.write(f"a #ws:{item_tag('r', 0)}", linked=True, episode_uuid="single")
    graph.write(f"a #ws:{item_tag('r', 0)}:11111111", linked=True, episode_uuid="witness")
    graph.write(f"b #ws:{item_tag('r', 1)}:11111111", linked=False, episode_uuid="member")
    built, _, episodes = agent(graph)
    monkeypatch.setattr(episodes, "delete_episodes", AsyncMock(side_effect=ConnectionError))
    with pytest.raises(ConnectionError):
        await built.clean_run_duplicates("r", 2)
    assert set(graph.episodes) == {"witness", "single", "member"}
    for _ in range(2):
        fresh, _, _ = agent(graph)
        await fresh.clean_run_duplicates("r", 2)
        assert set(graph.episodes) == {"single", "member"}


@pytest.mark.parametrize("before_delete", [False, True])
async def test_bulk_completion_during_cleanup(
    monkeypatch: pytest.MonkeyPatch, before_delete: bool
) -> None:
    import asyncio

    graph = Graph()
    writer, graphiti, _ = agent(graph, bulk=3)
    cleaner, _, episodes = agent(graph)
    bare = asyncio.Event()
    finish = asyncio.Event()

    async def write(batch: list[Any], **_kw: Any) -> None:
        for i, ep in enumerate(batch, 198):
            graph.write(ep.name, linked=False, episode_uuid=str(i))
        bare.set()
        await finish.wait()
        graph.episodes["198"]["linked"] = True

    monkeypatch.setattr(graphiti, "add_episode_bulk", write)
    task = asyncio.create_task(
        writer.run([], OntologyDefinition(), documents(201), run_id="r", start=198, stop=201)
    )
    async with asyncio.timeout(5):
        await bare.wait()
        graph.write(f"d #ws:{item_tag('r', 0)}:deadbeef", linked=False, episode_uuid="stale")
        original = episodes.delete_unlinked if before_delete else episodes.tagged

        async def interleave(group_id: str, keys: list[str], *args: Any) -> Any:
            if not before_delete:
                page = await original(group_id, keys)
            if not finish.is_set():
                finish.set()
                result = await task
                assert result.documents_processed == 3 and not result.pending
            if before_delete:
                return await original(group_id, keys, *args)
            return page

        monkeypatch.setattr(episodes, "delete_unlinked" if before_delete else "tagged", interleave)
        await cleaner.clean_run_duplicates("r", 201)
        assert finish.is_set()
        fresh, _, _ = agent(graph)
        await fresh.clean_run_duplicates("r", 201)
        assert set(graph.episodes) == {"198", "199", "200"}
