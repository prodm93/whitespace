"""An optional model call starts with at least five seconds left, or it does not start."""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest

from whitespace.agents._tool_loop import run_tool_loop
from whitespace.models.bedrock_provider import call_bedrock
from whitespace.models.dispatch_guard import DispatchGuard
from whitespace.models.openrouter_provider import call_openrouter
from whitespace.models.registry import ModelEntry, ModelPricing
from whitespace.models.router import ModelRouter
from whitespace.retrieval_errors import ExplorationDispatchStopped

_ANSWER = {"content": "done", "model_id": "m", "tool_calls": [], "stop_reason": "end"}
_CONVERSE = {"output": {"message": {"content": [{"text": "done"}]}}, "stopReason": "end_turn"}


class Clock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _entry(name: str, retries: int = 0) -> ModelEntry:
    pricing = ModelPricing(input_per_1m=1.0, output_per_1m=1.0)
    return ModelEntry(
        model_id=name, provider="p", timeout_seconds=30, retries=retries, pricing=pricing
    )


class Provider:
    """Records each attempt; an answer is a result, or an error after ``takes`` seconds."""

    def __init__(self, clock: Clock, *answers: Any, takes: float = 0.0) -> None:
        self.attempts: list[str] = []
        self._clock, self._answers, self._takes = clock, list(answers), takes

    async def call(self, entry: ModelEntry, *_args: Any, **_kw: Any) -> dict[str, Any]:
        self.attempts.append(entry.model_id)
        self._clock.now += self._takes
        answer = self._answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _router(provider: Provider, *entries: ModelEntry) -> ModelRouter:
    async def record(*_args: Any) -> None:
        return None

    registry = SimpleNamespace(get_chain=lambda _role: list(entries))
    return ModelRouter(registry, provider, SimpleNamespace(record=record))  # type: ignore[arg-type]


@pytest.mark.parametrize(("now", "attempts"), [(5.0, ["a"]), (5.001, [])])
async def test_the_first_call_needs_five_seconds(now: float, attempts: list[str]) -> None:
    clock = Clock(now)
    provider = Provider(clock, _ANSWER)
    guard = DispatchGuard(10.0, clock=clock)
    call = _router(provider, _entry("a")).call(role="r", messages=[], guard=guard)

    if attempts:
        assert (await call)["content"] == "done"
    else:
        with pytest.raises(ExplorationDispatchStopped):
            await call

    assert provider.attempts == attempts


async def test_a_retry_after_its_wait_is_checked_again() -> None:
    clock = Clock()
    provider = Provider(clock, ConnectionError("busy"), _ANSWER, takes=6.0)
    router = _router(provider, _entry("a", retries=2), _entry("b"))

    with pytest.raises(ExplorationDispatchStopped):
        await router.call(role="r", messages=[], guard=DispatchGuard(10.0, clock=clock))

    assert provider.attempts == ["a"]


async def test_a_fallback_model_is_checked_again() -> None:
    clock = Clock()
    provider = Provider(clock, ValueError("refused"), _ANSWER, takes=6.0)
    router = _router(provider, _entry("a"), _entry("b"))

    with pytest.raises(ExplorationDispatchStopped):
        await router.call(role="r", messages=[], guard=DispatchGuard(10.0, clock=clock))

    assert provider.attempts == ["a"]


async def test_a_call_with_no_guard_is_never_refused() -> None:
    provider = Provider(Clock(), ValueError("refused"), _ANSWER, takes=1000.0)

    result = await _router(provider, _entry("a"), _entry("b")).call(role="r", messages=[])

    assert result["content"] == "done"
    assert provider.attempts == ["a", "b"]


async def test_openrouter_is_not_called_after_the_limit() -> None:
    sent: list[Any] = []

    async def create(**kwargs: Any) -> None:
        sent.append(kwargs)

    client: Any = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    guard = DispatchGuard(4.0, clock=Clock())

    with pytest.raises(ExplorationDispatchStopped):
        await call_openrouter(client, "m", _entry("a"), [], 0.0, None, None, None, guard=guard)

    assert sent == []


@pytest.mark.parametrize("stop", ["late", "cancelled"])
async def test_a_bedrock_call_that_waited_in_the_queue_is_not_sent(stop: str) -> None:
    clock = Clock()
    guard = DispatchGuard(10.0, clock=clock)
    sent: list[Any] = []
    client = SimpleNamespace(converse=lambda **kwargs: sent.append(kwargs) or _CONVERSE)
    release, busy = threading.Event(), threading.Event()

    def occupy() -> None:
        busy.set()
        release.wait(5)

    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    first = loop.run_in_executor(None, occupy)
    while not busy.is_set():
        await asyncio.sleep(0.001)
    call = asyncio.create_task(
        call_bedrock(client, "m", _entry("a"), [], 0.0, None, None, None, guard=guard)
    )
    await asyncio.sleep(0.01)
    if stop == "late":
        clock.now = 5.001
    else:
        guard.cancel()
    release.set()
    await first

    with pytest.raises(ExplorationDispatchStopped):
        await call
    assert sent == []


async def test_a_bedrock_call_in_time_is_sent() -> None:
    client = SimpleNamespace(converse=lambda **_kwargs: _CONVERSE)
    guard = DispatchGuard(10.0, clock=Clock(5.0))

    result = await call_bedrock(client, "m", _entry("a"), [], 0.0, None, None, None, guard=guard)

    assert result["content"] == "done"


async def test_an_earlier_limit_shares_the_cancellation() -> None:
    clock = Clock()
    whole = DispatchGuard(90.0, clock=clock)
    action = whole.until(10.0)

    assert (action.remaining(), whole.until(500.0).remaining()) == (10.0, 90.0)
    whole.cancel()
    with pytest.raises(ExplorationDispatchStopped):
        action.check()


class _Tools:
    def tool_definitions(self) -> list[dict[str, Any]]:
        return [{"name": "look", "description": "", "parameters": {"type": "object"}}]

    async def dispatch(self, name: str, arguments: dict[str, Any]) -> str:
        return "seen"


async def test_the_tool_loop_checks_every_turn_and_reports_the_closing_text() -> None:
    clock = Clock()
    look = {**_ANSWER, "tool_calls": [{"id": "1", "name": "look", "arguments": {}}]}
    closing: list[str] = []

    async def explore(*answers: Any, takes: float) -> Provider:
        provider = Provider(clock, *answers, takes=takes)
        await run_tool_loop(
            _router(provider, _entry("a")),
            role="r",
            system_prompt="s",
            user_prompt="u",
            toolkit=_Tools(),
            max_tool_calls=8,
            guard=DispatchGuard(clock.now + 10.0, clock=clock),
            on_close=closing.append,
        )
        return provider

    assert (await explore(look, _ANSWER, takes=1.0)).attempts == ["a", "a"]
    assert closing == ["done"]
    with pytest.raises(ExplorationDispatchStopped):
        await explore(look, _ANSWER, takes=6.0)
    assert closing == ["done"]
