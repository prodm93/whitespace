"""A slice loop passes each cursor on, stops when no progress is made, and replays alike."""

from __future__ import annotations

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


def test_a_slice_loop_ends_on_done_and_passes_each_cursor_on() -> None:
    from _budget import run_slices

    context = FakeDurableContext(clock=FakeClock())
    seen: list[Any] = []

    async def action(before: dict[str, Any] | None, _deadline: Any) -> dict[str, Any]:
        seen.append(before["next"] if before else None)
        cursor = (before["next"] if before else 0) + 10
        return {"done": cursor >= 30, "next": cursor, "name": f"part-{cursor}"}

    results = run_slices(context, "embed", action)

    assert [r["next"] for r in results] == [10, 20, 30]
    assert seen == [None, 10, 20]
    assert context.step_calls == ["embed_1", "embed_2", "embed_3"]


def test_two_slices_with_no_progress_fail_the_job() -> None:
    from _budget import NoProgressError, run_slices

    context = FakeDurableContext(clock=FakeClock())

    async def stuck(_before: Any, _deadline: Any) -> dict[str, Any]:
        return {"done": False, "next": 0, "name": None}

    with pytest.raises(NoProgressError):
        run_slices(context, "dedup", stuck)

    assert context.step_calls == ["dedup_1", "dedup_2"]


def test_a_replay_makes_the_same_steps_and_runs_nothing_again() -> None:
    from _budget import run_slices, run_unit

    clock = FakeClock()
    clock.advance(500)
    first = FakeDurableContext(clock=clock)
    calls: list[str] = []

    async def action(before: dict[str, Any] | None, _deadline: Any) -> dict[str, Any]:
        calls.append("slice")
        cursor = (before["next"] if before else 0) + 1
        return {"done": cursor >= 2, "next": cursor, "name": None}

    def whole(context: FakeDurableContext) -> None:
        run_unit(context, "unit", _work(clock, 0))
        run_slices(context, "embed", action)

    whole(first)
    replay = FakeDurableContext(_journal=dict(first._journal), clock=FakeClock())
    before = len(calls)
    whole(replay)

    assert replay.step_calls == first.step_calls
    assert len(calls) == before
