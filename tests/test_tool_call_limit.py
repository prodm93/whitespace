"""Both BYOK and SaaS enforce the remaining tool-call allowance before every dispatch."""

from __future__ import annotations

from typing import Any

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
