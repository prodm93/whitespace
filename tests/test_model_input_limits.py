"""An optional model call goes only to a model that can take the whole request."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from _small_graph import cooling_graph

from whitespace.agents._council_exploration import ExplorationSession, exploration_guard, explore
from whitespace.agents._graph_action_inputs import DEFINITIONS
from whitespace.models._input_limits import WINDOWS, most_tokens, takes
from whitespace.models.dispatch_guard import DispatchGuard
from whitespace.models.registry import ModelEntry, ModelPricing, ModelRegistry
from whitespace.models.router import ModelRouter
from whitespace.retrieval_errors import ModelInputTooLong

_REGISTRY = ModelRegistry(Path(__file__).parents[1] / "model_registry.yaml")
_CONFIGURED = sorted(
    {entry.model_id for role in _REGISTRY.roles for entry in _REGISTRY.get_chain(role)}
)
_SMALL, _LARGE = "amazon.nova-micro-v1:0", "openai.gpt-5.4"
_ANSWER = {"content": "done", "tool_calls": []}


def _entry(model_id: str) -> ModelEntry:
    pricing = ModelPricing(input_per_1m=1.0, output_per_1m=1.0)
    return ModelEntry(
        model_id=model_id, provider="p", timeout_seconds=30, retries=0, pricing=pricing
    )


class _Provider:
    def __init__(self, *answers: Any) -> None:
        self.asked: list[str] = []
        self._answers = list(answers)

    async def call(self, entry: ModelEntry, *_args: Any, **_kw: Any) -> Any:
        self.asked.append(entry.model_id)
        return self._answers.pop(0) if self._answers else _ANSWER


def _router(provider: _Provider, *models: str) -> ModelRouter:
    async def record(*_args: Any) -> None:
        return None

    registry = SimpleNamespace(get_chain=lambda _role: [_entry(model) for model in models])
    return ModelRouter(registry, provider, SimpleNamespace(record=record))  # type: ignore[arg-type]


def _user(text: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": text}]


def _guard() -> DispatchGuard:
    return exploration_guard()


@pytest.mark.parametrize("model_id", _CONFIGURED)
def test_every_configured_model_has_its_own_limit(model_id: str) -> None:
    window = WINDOWS[model_id]

    assert 128_000 <= window.tokens <= 1_050_000
    assert 10_000 <= window.answer < window.tokens / 2


def test_a_request_is_never_counted_as_less_than_the_model_can_read() -> None:
    call = {"id": "t1", "name": "search_graph", "arguments": {"query": "温度 µ²"}}
    messages = [
        {"role": "system", "content": "s" * 100},
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "t1", "content": "温度" * 50},
    ]

    plain = most_tokens(messages, None)

    assert plain >= 100 + len(("温度" * 50).encode()) + len("search_graph")
    schemas = sum(len(json.dumps(tool)) for tool in DEFINITIONS)
    assert most_tokens(messages, list(DEFINITIONS)) >= plain + schemas
    assert most_tokens(_user("\ud83d"), None) > 0
    assert most_tokens(_user("温" * 1000), None) - most_tokens(_user(""), None) == 3000


def test_the_room_for_the_answer_and_the_tools_counts() -> None:
    window = WINDOWS[_SMALL]
    empty = most_tokens(_user(""), None)
    most = window.tokens - window.answer - empty

    assert most < window.tokens - window.answer - 2_000
    assert takes(_SMALL, most_tokens(_user("a" * most), None))
    assert not takes(_SMALL, most_tokens(_user("a" * (most + 1)), None))
    assert not takes(_SMALL, most_tokens(_user("a" * most), list(DEFINITIONS)))


def test_a_model_without_a_known_limit_gets_the_smallest_one() -> None:
    smallest = min(window.tokens - window.answer for window in WINDOWS.values())

    assert takes("new-model", smallest) and not takes("new-model", smallest + 1)


async def test_a_model_that_is_too_small_is_passed_over() -> None:
    provider = _Provider()

    await _router(provider, _SMALL, _LARGE).call(
        role="r", messages=_user("a" * 200_000), guard=_guard()
    )

    assert provider.asked == [_LARGE]


async def test_no_model_is_asked_when_none_can_take_the_request() -> None:
    provider = _Provider()

    with pytest.raises(ModelInputTooLong):
        await _router(provider, _SMALL, _LARGE).call(
            role="r", messages=_user("a" * 1_000_000), guard=_guard()
        )

    assert provider.asked == []


async def test_a_required_call_is_sent_whatever_its_length() -> None:
    provider = _Provider()

    await _router(provider, _SMALL).call(role="r", messages=_user("a" * 200_000))

    assert provider.asked == [_SMALL]


async def test_an_exploration_ends_with_its_evidence_when_the_next_turn_does_not_fit() -> None:
    search = {"id": "t1", "name": "search_graph", "arguments": {"query": "heat"}}
    provider = _Provider({"content": "", "tool_calls": [search]})
    guard, graph = _guard(), cooling_graph()
    window = WINDOWS[_SMALL]
    tools = graph.actions("G1", guard).tool_definitions()
    room = window.tokens - window.answer - most_tokens(_user(""), tools)

    explored = await explore(
        _router(provider, _SMALL),
        ExplorationSession(graph.actions("G1", guard), guard),
        role="gap_identifier_1",
        system_prompt="",
        user_prompt="a" * (room - 100),
    )

    assert provider.asked == [_SMALL]
    assert explored.evidence.ended == "length"
    assert len(explored.evidence.records) == 3 and explored.closing == ""
