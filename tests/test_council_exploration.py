"""One member's exploration: it reacts to results, stays in its limits and loses nothing seen."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from typing import Any

import pytest
from _small_graph import SmallGraph, cooling_graph

from whitespace.agents._council_exploration import (
    ExplorationSession,
    Explored,
    exploration_guard,
    explore,
)
from whitespace.models.dispatch_guard import DispatchGuard
from whitespace.retrieval_errors import RetrievalOwnershipError


def _calls(*calls: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        "content": "",
        "tool_calls": [
            {"id": f"t{n}", "name": name, "arguments": arguments}
            for n, (name, arguments) in enumerate(calls)
        ],
    }


def _say(text: str) -> dict[str, Any]:
    return {"content": text, "tool_calls": []}


class Member:
    """A model whose next answer depends on the last tool result, which it receives."""

    def __init__(self, answer: Callable[[int, str], Any]) -> None:
        self._answer = answer
        self.turns: list[list[dict[str, Any]]] = []

    async def call(self, *, messages: list[dict[str, Any]], **_kw: Any) -> dict[str, Any]:
        self.turns.append(list(messages))
        answer = self._answer(len(self.turns), str(messages[-1]["content"]))
        if isinstance(answer, BaseException):
            raise answer
        return await answer if asyncio.iscoroutine(answer) else answer


async def _explore(member: Member, graph: SmallGraph, guard: DispatchGuard) -> Explored:
    return await explore(
        member,  # type: ignore[arg-type]
        ExplorationSession(graph.actions("G2", guard), guard),
        role="gap_identifier_2",
        system_prompt="explore",
        user_prompt="profile",
    )


def _guard(seconds: float = 60.0) -> DispatchGuard:
    return exploration_guard(seconds / 0.2)


async def test_the_next_action_follows_from_the_last_result() -> None:
    def answer(turn: int, last: str) -> dict[str, Any]:
        if turn == 1:
            return _calls(("search_graph", {"query": "heat"}))
        if turn == 2:
            return _calls(("read_episode", {"source": re.search(r"source_\w+", last)[0]}))  # type: ignore[index]
        return _say("The cooling study shows a limit.")

    member = Member(answer)

    explored = await _explore(member, cooling_graph(), _guard())

    assert explored.closing == "The cooling study shows a limit."
    assert explored.evidence.ended == "finished"
    assert [note.tool for note in explored.evidence.actions] == ["search_graph", "read_episode"]
    assert "Cooling study text." in member.turns[2][-1]["content"]


async def test_the_eighth_action_is_kept_and_no_further_model_call_is_made() -> None:
    member = Member(lambda _turn, _last: _calls(*[("list_entities", {"query": "heat"})] * 3))

    explored = await _explore(member, cooling_graph(), _guard())

    assert explored.evidence.ended == "cap"
    assert len(explored.evidence.actions) == 8
    assert len(member.turns) == 3
    assert explored.closing == ""


async def test_refused_calls_use_up_the_allowance() -> None:
    member = Member(lambda _turn, _last: _calls(("search_graph", {"query": ""})))

    explored = await _explore(member, cooling_graph(), _guard())

    assert [note.status for note in explored.evidence.actions] == ["invalid_action"] * 8


async def test_a_model_failure_keeps_what_was_seen() -> None:
    def answer(turn: int, _last: str) -> Any:
        first = _calls(("search_graph", {"query": "heat"}))
        return first if turn == 1 else RuntimeError("All models failed")

    explored = await _explore(Member(answer), cooling_graph(), _guard())

    assert explored.evidence.ended == "failed"
    assert len(explored.evidence.records) == 3


async def test_too_little_time_for_a_turn_ends_the_exploration_with_its_evidence() -> None:
    now = [0.0]
    guard = DispatchGuard(30.0, clock=lambda: now[0])

    async def answer(_turn: int) -> dict[str, Any]:
        guard.check()
        now[0] += 20.0
        return _calls(("search_graph", {"query": "heat"}))

    explored = await _explore(Member(lambda turn, _last: answer(turn)), cooling_graph(), guard)

    assert explored.evidence.ended == "deadline"
    assert len(explored.evidence.records) == 3


async def test_a_model_that_does_not_answer_is_left_at_the_time_limit() -> None:
    async def answer(turn: int) -> dict[str, Any]:
        if turn == 2:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                await asyncio.sleep(30)
        return _calls(("search_graph", {"query": "heat"}))

    started = asyncio.get_running_loop().time()

    explored = await _explore(
        Member(lambda turn, _last: answer(turn)), cooling_graph(), _guard(0.5)
    )

    assert explored.evidence.ended == "deadline"
    assert len(explored.evidence.records) == 3
    assert asyncio.get_running_loop().time() - started < 5


async def test_a_foreign_record_is_raised_out_of_the_exploration() -> None:
    graph = cooling_graph()
    graph.fact("f-forged", "tim", "theirs", "Forged link.")
    member = Member(lambda _turn, _last: _calls(("search_graph", {"query": "heat"})))

    with pytest.raises(RetrievalOwnershipError):
        await _explore(member, graph, _guard())

    assert len(member.turns) == 1


async def test_a_cancelled_council_stops_the_member() -> None:
    asking = asyncio.Event()
    stopped: list[bool] = []

    async def answer() -> dict[str, Any]:
        asking.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            stopped.append(True)
            raise
        return _say("never")

    guard = _guard()
    work = asyncio.create_task(
        _explore(Member(lambda _turn, _last: answer()), cooling_graph(), guard)
    )
    await asyncio.wait_for(asking.wait(), 5)
    work.cancel()

    with pytest.raises(asyncio.CancelledError):
        await work
    await asyncio.sleep(0)
    assert stopped == [True]
    assert guard.remaining() == 0.0


@pytest.mark.parametrize(
    ("work_left", "seconds"), [(None, 90.0), (1000.0, 90.0), (300.0, 60.0), (-5.0, 0.0)]
)
def test_the_time_is_a_fifth_of_the_stage_and_at_most_ninety_seconds(
    work_left: float | None, seconds: float
) -> None:
    assert exploration_guard(work_left, clock=lambda: 100.0).remaining() == seconds
