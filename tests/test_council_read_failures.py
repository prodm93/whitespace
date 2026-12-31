"""How a council member handles graph read failures, loss of access and deadlines."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest
from _small_graph import cooling_graph
from neo4j.exceptions import AuthError, ServiceUnavailable

from whitespace.agents._tool_loop import TerminalToolError
from whitespace.models.dispatch_guard import DispatchGuard
from whitespace.retrieval_errors import (
    ExplorationDispatchStopped,
    RetrievalFatalError,
    RetrievalOwnershipError,
)


@pytest.mark.protects("graph-calls-one-group-only")
@pytest.mark.parametrize("tool", ["search_graph", "list_entities", "search_episodes"])
async def test_a_record_of_another_owner_ends_the_run(tool: str) -> None:
    graph = cooling_graph()
    graph.fact("f-theirs", "theirs", "theirs", "Secret.", group_id="u2")
    graph.leaks = True

    with pytest.raises(TerminalToolError) as caught:
        await graph.actions().dispatch(tool, {"query": "heat"})

    assert isinstance(caught.value.__cause__, RetrievalOwnershipError)


@pytest.mark.protects("graph-calls-one-group-only")
@pytest.mark.parametrize(
    "call",
    [("inspect_entity", {"entity_name": "Thermal"}), ("search_graph", {"query": "heat"})],
)
async def test_an_own_fact_with_a_foreign_end_ends_the_run(call: tuple[str, Any]) -> None:
    graph = cooling_graph()
    graph.fact("f-forged", "tim", "theirs", "Forged link.")

    with pytest.raises(TerminalToolError) as caught:
        await graph.actions().dispatch(*call)

    assert isinstance(caught.value.__cause__, RetrievalOwnershipError)


async def test_a_failed_read_is_reported_as_unknown_and_logs_no_words(
    caplog: pytest.LogCaptureFixture,
) -> None:
    graph = cooling_graph()
    graph.error = ServiceUnavailable("distinctive-secret")
    actions = graph.actions()

    with caplog.at_level(logging.DEBUG):
        text = await actions.dispatch("search_graph", {"query": "private-words"})

    assert text.startswith("unavailable: ")
    assert "private-words" not in caplog.text and "distinctive-secret" not in caplog.text
    graph.error = None
    assert "[G1.1]" in await actions.dispatch("search_graph", {"query": "heat"})
    assert [note.status for note in actions.close("finished").actions] == ["unavailable", "ok"]


async def test_a_refused_login_ends_the_run() -> None:
    graph = cooling_graph()
    graph.error = AuthError("no")

    with pytest.raises(TerminalToolError) as caught:
        await graph.actions().dispatch("inspect_entity", {"entity_name": "Battery"})

    assert isinstance(caught.value.__cause__, RetrievalFatalError)


async def test_facts_are_kept_when_only_their_documents_cannot_be_read() -> None:
    graph = cooling_graph()
    whole = graph.answer

    def answer(query: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        if "Episodic" in query:
            raise ServiceUnavailable("down")
        return whole(query, params)

    graph.answer = answer  # type: ignore[method-assign]
    actions = graph.actions()

    text = await actions.dispatch("search_graph", {"query": "heat"})

    assert "[G1.2]" in text
    (source,) = actions.close("finished").sources
    assert source.source.status == "unread"


async def test_nothing_is_read_or_recorded_after_the_time_has_passed() -> None:
    now = [0.0]
    guard = DispatchGuard(10.0, clock=lambda: now[0])
    graph = cooling_graph()
    actions = graph.actions(guard=guard)

    async def late() -> None:
        now[0] = 10.0

    graph.wait = late
    with pytest.raises(TerminalToolError) as during:
        await actions.dispatch("search_graph", {"query": "heat"})
    assert "read" not in graph.reads
    previous = list(graph.reads)
    with pytest.raises(TerminalToolError):
        await actions.dispatch("search_graph", {"query": "heat"})

    assert isinstance(during.value.__cause__, ExplorationDispatchStopped)
    assert graph.reads == previous
    assert actions.close("deadline").records == ()


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("search_graph", {"query": "heat"}),
        ("list_entities", {"query": "heat"}),
        ("inspect_entity", {"entity_name": "Tim"}),
        ("search_episodes", {"query": "heat"}),
    ],
)
async def test_a_result_that_comes_while_the_read_is_being_stopped_is_not_recorded(
    monkeypatch: pytest.MonkeyPatch, name: str, arguments: dict[str, str]
) -> None:
    monkeypatch.setattr("whitespace.agents._graph_actions._ACTION_SECONDS", 0.05)
    graph = cooling_graph()
    actions = graph.actions()

    async def answers_when_stopped() -> None:
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            graph.wait = None

    graph.wait = answers_when_stopped
    text = await actions.dispatch(name, arguments)

    seen = actions.close("finished")
    assert text.startswith("unavailable")
    assert [note.status for note in seen.actions] == ["unavailable"]
    assert seen.records == () and seen.sources == ()


async def test_a_result_after_the_close_is_dropped() -> None:
    graph = cooling_graph()
    actions = graph.actions()
    reading, answer = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        reading.set()
        await answer.wait()

    graph.wait = hold
    call = asyncio.create_task(actions.dispatch("search_graph", {"query": "heat"}))
    await reading.wait()
    before = actions.close("deadline")
    answer.set()

    with pytest.raises(TerminalToolError):
        await call
    assert before.records == () and actions.close("deadline").records == ()


async def test_expiry_at_the_owner_check_cannot_hide_a_foreign_end() -> None:
    graph = cooling_graph()
    graph.fact("forged", "tim", "theirs", "Foreign end.")
    guard = DispatchGuard(10, clock=lambda: 10 if "read" in graph.reads else 0)
    actions = graph.actions(guard=guard)

    with pytest.raises(TerminalToolError) as caught:
        await actions.dispatch("search_graph", {"query": "heat"})

    assert isinstance(caught.value.__cause__, RetrievalOwnershipError)
    assert graph.reads[-1] == "read"
    assert actions.close("deadline").records == ()
