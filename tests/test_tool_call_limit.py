"""Both BYOK and SaaS enforce the remaining tool-call allowance before every dispatch."""

from __future__ import annotations

import sys
from typing import Any
from unittest.mock import MagicMock

from _saas_helpers import (
    _DONE,
    FakeDurableContext,
    FakePipeline,
    FakeRouter,
    FakeStore,
    _evt,
    install_runtime,
)

from whitespace.agents._tool_loop import run_tool_loop


class _CountingToolkit:
    def __init__(self) -> None:
        self.dispatched: list[str] = []

    def tool_definitions(self) -> list[dict[str, Any]]:
        return [{"name": "ping", "description": "ping", "parameters": {"type": "object"}}]

    async def dispatch(self, name: str, arguments: dict[str, Any]) -> str:
        self.dispatched.append(str(arguments.get("n", name)))
        return "ok"


class _ScriptedLoopRouter:
    def __init__(self, turns: list[list[dict[str, Any]]]) -> None:
        self._turns = list(turns)

    async def call(self, **_kw: Any) -> dict[str, Any]:
        if not self._turns:
            return {"content": "done", "tool_calls": []}
        return {"content": "", "tool_calls": self._turns.pop(0)}


def _call(cid: str, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"id": cid, "name": name, "arguments": args or {}}


async def test_byok_tool_loop_enforces_limit_across_multi_call_turns() -> None:
    turns = [[_call(f"t{i}", "ping", {"n": i})] for i in range(11)]
    turns.append([_call("t11", "ping", {"n": 11}), _call("t12", "ping", {"n": 12})])
    toolkit = _CountingToolkit()

    await run_tool_loop(
        _ScriptedLoopRouter(turns),  # type: ignore[arg-type]
        role="orchestrator",
        system_prompt="s",
        user_prompt="u",
        toolkit=toolkit,
        max_tool_calls=12,
    )

    assert len(toolkit.dispatched) == 12
    assert toolkit.dispatched[-1] == "11"


def test_saas_handler_enforces_limit_across_multi_call_turns(
    monkeypatch: Any, request: Any
) -> None:
    import handler

    dispatched: list[str] = []
    real_dispatch = handler.dispatch_tool

    def _recording_dispatch(call: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        dispatched.append(call["id"])
        return real_dispatch(call, *args, **kwargs)

    monkeypatch.setattr(handler, "dispatch_tool", _recording_dispatch)
    pipeline = FakePipeline()
    turns = [
        {"content": "", "tool_calls": [_call(f"t{i}", "get_status")], "stop_reason": "tool_use"}
        for i in range(11)
    ]
    turns.append(
        {
            "content": "",
            "tool_calls": [_call("t11", "get_status"), _call("t12", "get_status")],
            "stop_reason": "tool_use",
        }
    )
    pipeline.router = FakeRouter([*turns, _DONE])
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    monkeypatch.setitem(sys.modules, "boto3", MagicMock())
    monkeypatch.setattr(handler, "_validate_and_start", lambda _jid, _uid: "not_required")

    handler.handler(_evt("j1", "Check", user_id="u1"), FakeDurableContext())

    assert len(dispatched) == 12
    assert "t12" not in dispatched


def test_saas_two_queries_in_one_turn_get_distinct_step_names(
    monkeypatch: Any, request: Any
) -> None:
    import handler

    asked: list[str] = []

    class _QueryPipeline(FakePipeline):
        async def query(self, question: str) -> str:
            asked.append(question)
            return f"ans:{question}"

    pipeline = _QueryPipeline()
    pipeline.router = FakeRouter(
        [
            {
                "content": "",
                "tool_calls": [
                    _call("q0", "query_knowledge_graph", {"question": "first"}),
                    _call("q1", "query_knowledge_graph", {"question": "second"}),
                ],
                "stop_reason": "tool_use",
            },
            _DONE,
        ]
    )
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    monkeypatch.setitem(sys.modules, "boto3", MagicMock())
    monkeypatch.setattr(handler, "_validate_and_start", lambda _jid, _uid: "not_required")
    ctx = FakeDurableContext()

    handler.handler(_evt("j2", "Ask both", user_id="u1"), ctx)

    assert asked == ["first", "second"]
    assert "query-0-0" in ctx.step_calls
    assert "query-0-1" in ctx.step_calls
