"""The steps of a run that can pause: first half, an interrupt for the answers, second half."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, TypedDict

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, StateGraph
from langgraph.types import interrupt

from whitespace.orchestration._council_halves import CouncilHalves


class _ShellState(TypedDict, total=False):
    mid: dict[str, Any]
    answers: list[dict[str, Any]]
    result: dict[str, Any]


class CouncilFailed(Exception):
    """Takes a failure of the council through LangGraph, apart from what LangGraph raises."""

    def __init__(self, error: Exception) -> None:
        super().__init__(type(error).__name__)
        self.error = error


@contextmanager
def _council() -> Iterator[None]:
    try:
        yield
    except Exception as error:
        raise CouncilFailed(error) from None


def build_graph(halves: CouncilHalves, saver: AsyncSqliteSaver, sent: list[dict[str, Any]]) -> Any:
    """The graph of a run whose second half uses the answers in ``sent``.

    They are not read from the saved state: LangGraph loads the newest step by its time, so after
    a change of the clock that state can hold older answers. The result is saved with them.
    """

    async def first_half(state: _ShellState) -> dict[str, Any]:
        with _council():
            return {"mid": await halves.first(state["mid"])}

    def route(state: _ShellState) -> str:
        return "ask_user" if state["mid"].get("pending_questions") else "second_half"

    def ask_user(state: _ShellState) -> dict[str, Any]:
        interrupt(state["mid"]["pending_questions"])
        return {}

    async def second_half(state: _ShellState) -> dict[str, Any]:
        with _council():
            return {"answers": sent, "result": await halves.second(state["mid"], sent)}

    builder = StateGraph(_ShellState)
    builder.add_node("first_half", first_half)
    builder.add_node("ask_user", ask_user)
    builder.add_node("second_half", second_half)
    builder.set_entry_point("first_half")
    builder.add_conditional_edges(
        "first_half", route, {"ask_user": "ask_user", "second_half": "second_half"}
    )
    builder.add_edge("ask_user", "second_half")
    builder.add_edge("second_half", END)
    return builder.compile(checkpointer=saver)
