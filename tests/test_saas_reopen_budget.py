"""A run that a retirement dropped is opened again inside a step's time, never below its floor."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from _durable_fakes import FakeClock, FakeDurableContext
from _saas_helpers import fake_runtime


@pytest.fixture(autouse=True)
def _runtime(monkeypatch: Any, request: Any) -> None:
    fake_runtime(monkeypatch, request)


def _work(clock: FakeClock, seconds: float) -> Any:
    async def action(_deadline: Any) -> dict[str, Any]:
        clock.advance(seconds)
        return {"ok": True}

    return action


def test_a_run_reopened_first_is_counted_before_the_step_takes_its_time(
    monkeypatch: Any,
) -> None:
    import _runtime
    from _budget import RESERVE_SECONDS, UNIT_SECONDS, run_unit

    clock = FakeClock()
    clock.advance(209)
    context = FakeDurableContext(clock=clock)
    starts: list[float] = []

    async def reopen(_owner: str) -> None:
        clock.advance(5)

    async def action(_deadline: Any) -> dict[str, Any]:
        starts.append(clock.remaining())
        return {"ok": True}

    monkeypatch.setattr(_runtime, "open_run", reopen)
    monkeypatch.setattr(_runtime, "_reopen_for", "u1")

    assert run_unit(context, "unit", action) == {"ok": True}
    assert context.step_calls == ["unit", "unit_again1"]
    assert all(left - RESERVE_SECONDS >= UNIT_SECONDS for left in starts)


def test_an_invocation_below_its_floor_hands_over_before_any_reopen(
    monkeypatch: Any,
) -> None:
    import _runtime
    from _budget import run_unit

    clock = FakeClock()
    clock.advance(800)
    context = FakeDurableContext(clock=clock)
    reopened_in: list[int] = []

    async def reopen(_owner: str) -> None:
        reopened_in.append(clock.invocations)

    monkeypatch.setattr(_runtime, "open_run", reopen)
    monkeypatch.setattr(_runtime, "_reopen_for", "u1")

    assert run_unit(context, "unit", _work(clock, 0)) == {"ok": True}
    assert context._journal["unit"] == {"handover": True, "remaining": 100}
    assert reopened_in == [2]


def test_a_reopen_past_the_steps_time_hands_over_and_the_next_invocation_opens_it(
    monkeypatch: Any,
) -> None:
    import _runtime
    from _budget import run_unit

    clock = FakeClock()
    context = FakeDurableContext(clock=clock)
    tries: list[int] = []

    async def reopen(_owner: str) -> None:
        tries.append(clock.invocations)
        if len(tries) == 1:
            await asyncio.sleep(5)

    monkeypatch.setattr(_runtime, "open_run", reopen)
    monkeypatch.setattr(_runtime, "_reopen_for", "u1")

    assert run_unit(context, "unit", _work(clock, 0), floor=0, cap=0.05) == {"ok": True}
    assert context.step_calls == ["unit", "unit_again1"]
    assert context._journal["unit"]["handover"] is True
    assert tries == [1, 2]
    assert _runtime._reopen_for is None
