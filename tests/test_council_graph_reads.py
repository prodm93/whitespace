"""The strict graph reads of the councils: one owner, one limit each, and typed failures."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest
from _council_read_fakes import edge_row, graph_tools
from _small_graph import cooling_graph
from neo4j.exceptions import AuthError, Forbidden, ServiceUnavailable

from whitespace.retrieval_errors import (
    CouncilReadError,
    RetrievalFatalError,
    RetrievalOwnershipError,
)

_SECRET = "distinctive-secret-7391"


async def test_two_searches_at_once_keep_their_own_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    tools = graph_tools(monkeypatch, [edge_row(n) for n in range(30)])

    few, many = await asyncio.gather(
        tools.edges.search_facts("query", "u1", limit=3),
        tools.edges.search_facts("query", "u1", limit=9),
    )

    assert (len(few), len(many)) == (3, 9)
    assert few[0].properties["fact"] == "fact 0"


@pytest.mark.protects("graph-calls-one-group-only")
async def test_a_fact_of_another_owner_stops_the_read(monkeypatch: pytest.MonkeyPatch) -> None:
    tools = graph_tools(monkeypatch, [edge_row(1), edge_row(2, group_id="u2")])

    with pytest.raises(RetrievalOwnershipError):
        await tools.edges.search_facts("query", "u1", limit=5)


async def test_no_matching_fact_is_an_empty_result(monkeypatch: pytest.MonkeyPatch) -> None:
    assert await graph_tools(monkeypatch).edges.search_facts("query", "u1", limit=5) == []


@pytest.mark.parametrize(
    "error", [ServiceUnavailable(_SECRET), ConnectionError(_SECRET), TypeError(_SECRET)]
)
async def test_a_failed_search_is_an_error_and_logs_no_query(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    tools = graph_tools(monkeypatch, error=error)

    with caplog.at_level(logging.DEBUG), pytest.raises(CouncilReadError) as caught:
        await tools.edges.search_facts(_SECRET, "u1", limit=5)

    assert _SECRET not in caplog.text
    assert _SECRET not in str(caught.value)
    assert caught.value.__suppress_context__


@pytest.mark.parametrize("error", [AuthError("no"), Forbidden("no")])
async def test_a_refused_login_is_fatal_and_never_an_empty_graph(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def refuse(_query: str, _params: dict[str, Any]) -> list[dict[str, Any]]:
        raise error

    tools = graph_tools(monkeypatch, error=error, answer=refuse)

    for read in (
        tools.edges.search_facts("query", "u1", limit=5),
        tools.nodes.read_names(["n"], "u1"),
        tools.episodes.read_sources(["e"], "u1", chars=10),
    ):
        with pytest.raises(RetrievalFatalError):
            await read


async def test_a_timeout_stays_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    tools = graph_tools(monkeypatch, error=TimeoutError())

    with pytest.raises(TimeoutError):
        await tools.edges.search_facts("query", "u1", limit=5)


async def test_names_and_sources_are_read_for_one_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[dict[str, Any]] = []

    def answer(query: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        asked.append(params)
        assert "group_id = $group_id" in query
        if "Episodic" in query:
            return [
                {
                    "uuid": "e1",
                    "name": "paper.pdf #ws:abc:0",
                    "excerpt": "text",
                    "clipped": True,
                    "date": "2026-02-01",
                }
            ]
        return [{"uuid": "n1", "name": "Sensor"}, {"uuid": "n2", "name": None}]

    tools = graph_tools(monkeypatch, answer=answer)

    assert await tools.nodes.read_names(["n1", "n2", "n1"], "u1") == {"n1": "Sensor", "n2": ""}
    sources = await tools.episodes.read_sources(["e1", "e2"], "u1", chars=4)
    assert set(sources) == {"e1"}
    assert (sources["e1"].excerpt, sources["e1"].clipped) == ("text", True)
    assert [p["group_id"] for p in asked] == ["u1", "u1"]
    assert asked[1]["chars"] == 4


async def test_failed_name_and_source_reads_are_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_query: str, _params: dict[str, Any]) -> list[dict[str, Any]]:
        raise ServiceUnavailable(_SECRET)

    tools = graph_tools(monkeypatch, answer=fail)

    with pytest.raises(CouncilReadError):
        await tools.nodes.read_names(["n1"], "u1")
    with pytest.raises(CouncilReadError):
        await tools.episodes.read_sources(["e1"], "u1", chars=4)
    assert await tools.nodes.fetch_node_names(["n1"], "u1") == {}
    assert await tools.episodes.fetch_episode_chunks(["e1"], "u1") == {}


async def test_searches_that_work_and_fail_together_log_no_query(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    works = graph_tools(monkeypatch, [edge_row(1)])
    fails = graph_tools(monkeypatch, error=ServiceUnavailable(_SECRET))

    with caplog.at_level(logging.INFO):
        found, failed = await asyncio.gather(
            works.edges.search_facts(f"{_SECRET} one", "u1", limit=5),
            fails.edges.search_facts(f"{_SECRET} two", "u1", limit=5),
            return_exceptions=True,
        )

    assert len(found) == 1 and isinstance(failed, CouncilReadError)  # type: ignore[arg-type]
    assert "Fact search failed (ServiceUnavailable)" in caplog.text
    assert _SECRET not in caplog.text


@pytest.mark.protects("graph-calls-one-group-only")
async def test_a_fact_that_leaves_the_owners_graph_stops_the_entity_read() -> None:
    graph = cooling_graph()
    graph.fact("f-forged", "tim", "theirs", "Forged link.")

    assert len(await graph.tools().edges.incident_facts("pack", "u1", limit=5)) == 2
    with pytest.raises(RetrievalOwnershipError):
        await graph.tools().edges.incident_facts("tim", "u1", limit=5)
