"""The ideators explore and draft through the real router, in both provider formats."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _ideation_council_helpers import ROLES, idea, ideation

from whitespace.config import Config
from whitespace.models.providers import ProviderFactory
from whitespace.models.registry import ModelRegistry
from whitespace.models.router import ModelRouter
from whitespace.observability.cost_tracker import CostTracker

_REGISTRY = ModelRegistry(Path(__file__).parents[1] / "model_registry.yaml")
_MODELS = {role: _REGISTRY.get_chain(role)[0].model_id for role in ROLES}


class Wire:
    """Answers in a provider's own format; ``requests`` are what reached the provider."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def next_calls(self, results: list[str]) -> list[tuple[str, dict[str, Any]]]:
        """Two calls at first, then the source that the second one found, then none."""
        if not results:
            return [
                ("search_graph", {"query": "heat"}),
                ("search_episodes", {"query": "housing"}),
            ]
        if len(results) == 2:
            return [("read_episode", {"source": re.findall(r"source_\w+", results[1])[0]})]
        return []


class OpenRouter(Wire):
    async def create(self, **request: Any) -> Any:
        self.requests.append(request)
        sent = request["messages"]
        mine = [r for r in self.requests if r["model"] == request["model"]]
        calls = self.next_calls([m["content"] for m in sent if m["role"] == "tool"])
        if "tools" not in request:
            text, calls = _draft(sent[-1]["content"]), []
        else:
            text = "" if calls else "I saw heat limits."
        message = SimpleNamespace(
            content=text,
            tool_calls=[
                SimpleNamespace(
                    id=f"call-{len(mine)}-{n}",
                    function=SimpleNamespace(name=name, arguments=json.dumps(arguments)),
                )
                for n, (name, arguments) in enumerate(calls)
            ],
        )
        usage = SimpleNamespace(prompt_tokens=100, completion_tokens=10)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)

    def install(self, factory: ProviderFactory) -> None:
        completions = SimpleNamespace(create=self.create)
        factory._openrouter_client = SimpleNamespace(  # type: ignore[assignment]
            chat=SimpleNamespace(completions=completions)
        )

    @staticmethod
    def results(request: dict[str, Any]) -> list[str]:
        return [m["content"] for m in request["messages"] if m["role"] == "tool"]


class Bedrock(Wire):
    def converse(self, **request: Any) -> dict[str, Any]:
        self.requests.append(request)
        roles = [turn["role"] for turn in request["messages"]]
        assert roles == ["user", "assistant"] * (len(roles) // 2) + ["user"]
        calls = self.next_calls(self.results(request))
        if "toolConfig" not in request:
            return _converse([{"text": _draft(request["messages"][-1]["content"][0]["text"])}])
        blocks = [
            {"toolUse": {"toolUseId": f"use-{len(roles)}-{n}", "name": name, "input": arguments}}
            for n, (name, arguments) in enumerate(calls)
        ]
        return _converse(blocks or [{"text": "I saw heat limits."}])

    def install(self, factory: ProviderFactory) -> None:
        factory._bedrock_client = self

    @staticmethod
    def results(request: dict[str, Any]) -> list[str]:
        return [
            block["toolResult"]["content"][0]["text"]
            for turn in request["messages"]
            for block in turn["content"]
            if "toolResult" in block
        ]


def _converse(blocks: list[dict[str, Any]]) -> dict[str, Any]:
    used = any("toolUse" in block for block in blocks)
    return {
        "output": {"message": {"content": blocks}},
        "stopReason": "tool_use" if used else "end_turn",
        "usage": {"inputTokens": 100, "outputTokens": 10},
    }


def _draft(prompt: str) -> str:
    """An idea that cites the member's own first record; nothing for the novelty checks."""
    if "## SELECTED NEEDS" not in prompt:
        return json.dumps({"queries": [], "decisions": []})
    key = re.findall(r"^- \[(I\d\.\d+)\]", prompt, re.M)[0]
    return json.dumps({"ideas": [idea("Housing", key)], "questions_for_user": []})


@pytest.mark.parametrize(("mode", "wire"), [("byok", OpenRouter()), ("saas", Bedrock())])
async def test_every_ideator_explores_in_turns_and_then_drafts(mode: Any, wire: Any) -> None:
    config = Config(_env_file=None, mode=mode)  # type: ignore[call-arg]
    factory = ProviderFactory(config)
    wire.install(factory)
    costs = AsyncMock(spec=CostTracker)
    run = ideation(router=ModelRouter(_REGISTRY, factory, costs))

    state = await run.first()

    assert [c.source_model for c in state["candidates"]] == list(_MODELS.values())
    for number, role in enumerate(ROLES, 1):
        member = state["evidence_by_role"][role]
        assert [a["tool"] for a in member["actions"]] == [
            "search_graph",
            "search_episodes",
            "read_episode",
        ]
        assert member["ended"] == "finished"
        assert state["candidates"][number - 1].description.endswith(f"[I{number}.1].")
    turns = [r for r in wire.requests if "tools" in r or "toolConfig" in r]
    others = [r for r in wire.requests if r not in turns]
    assert [len(wire.results(turn)) for turn in turns].count(3) == 3
    assert len(turns) == 9
    assert max(len(text) for turn in turns for text in wire.results(turn)) <= 6_000
    assert len([r for r in others if "## SELECTED NEEDS" in str(r)]) == 3
    assert all(wire.results(request) == [] for request in others)
    assert costs.record.await_count == len(wire.requests)
