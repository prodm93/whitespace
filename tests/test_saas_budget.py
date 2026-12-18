"""A SaaS step works only with enough of the invocation left, and hands over otherwise."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from _durable_fakes import FakeClock, FakeDurableContext
from _saas_helpers import fake_runtime


@pytest.fixture(autouse=True)
def _runtime(monkeypatch: Any, request: Any) -> None:
    fake_runtime(monkeypatch, request)


def _work(clock: FakeClock, seconds: float, result: dict[str, Any] | None = None) -> Any:
    async def action(_deadline: Any) -> dict[str, Any]:
        clock.advance(seconds)
        return result or {"ok": True}

    return action


def test_with_enough_time_one_step_does_the_work_and_nothing_waits() -> None:
    from _budget import run_unit

    clock = FakeClock()
    context = FakeDurableContext(clock=clock)

    assert run_unit(context, "unit", _work(clock, 10)) == {"ok": True}
    assert (context.step_calls, context.waits) == (["unit"], [])
    assert context.configs["unit"].retry_strategy == ("retry", 3)


@pytest.mark.protects("no-saas-step-runs-into-the-end-of-its-invocation")
def test_with_too_little_time_the_step_hands_over_and_the_next_does_the_work() -> None:
    from _budget import run_unit

    clock = FakeClock()
    clock.advance(500)
    context = FakeDurableContext(clock=clock)

    assert run_unit(context, "unit", _work(clock, 10)) == {"ok": True}
    assert context.step_calls == ["unit", "unit_again1"]
    assert context.waits == [("unit_handover1", 1)]
    assert context.started_with["unit_again1"] == 900


def test_three_handovers_in_a_row_fail_the_job() -> None:
    from _budget import HandoverError, run_unit

    clock = FakeClock()
    context = FakeDurableContext(clock=clock)

    with pytest.raises(HandoverError):
        run_unit(context, "unit", _work(clock, 0), floor=2000)

    assert context.step_calls == ["unit", "unit_again1", "unit_again2"]


@pytest.mark.protects("a-wait-that-ends-at-once-starts-no-short-work")
def test_a_first_wait_that_ends_at_once_is_followed_by_one_past_the_invocation() -> None:
    from _budget import UNIT_SECONDS, run_unit

    clock = FakeClock()
    clock.advance(500)
    context = FakeDurableContext(clock=clock, complete_at_once={"unit_handover1"})

    run_unit(context, "unit", _work(clock, 10))

    assert context.step_calls == ["unit", "unit_again1", "unit_again2"]
    assert context._journal["unit_again1"] == {"handover": True, "remaining": 400}
    assert context.waits == [("unit_handover1", 1), ("unit_handover2", 405)]
    assert context.started_with["unit_again2"] - 90 >= UNIT_SECONDS


@pytest.mark.protects("a-wait-that-ends-at-once-starts-no-short-work")
def test_with_every_short_wait_ending_at_once_no_work_starts_below_its_floor() -> None:
    from _budget import UNIT_SECONDS, run_unit

    clock = FakeClock()
    names = {f"u{i}_handover1" for i in range(6)}
    context = FakeDurableContext(clock=clock, complete_at_once=names)

    for index in range(6):
        run_unit(context, f"u{index}", _work(clock, 250))

    worked = [name for name in context._journal if context._journal[name] == {"ok": True}]
    assert len(worked) == 6
    assert all(context.started_with[name] - 90 >= UNIT_SECONDS for name in worked)


def test_a_stage_past_its_time_box_fails_once_and_is_not_tried_again() -> None:
    from _budget import StageTimeoutError, run_unit

    context = FakeDurableContext()

    async def slow(_deadline: Any) -> dict[str, Any]:
        await asyncio.sleep(5)
        return {}

    started = time.monotonic()
    with pytest.raises(StageTimeoutError):
        run_unit(context, "stage", slow, floor=0, cap=0.05)

    assert time.monotonic() - started < 1.0
    assert context.step_calls == ["stage"]
    assert context._journal["stage"] == {"timed_out": True}


def test_a_finished_step_logs_its_duration_with_the_root_logger_at_warning(
    monkeypatch: Any,
) -> None:
    import logging

    from _budget import run_unit

    lines: list[str] = []
    collector = logging.Handler()
    collector.emit = lambda record: lines.append(record.getMessage())  # type: ignore[method-assign]
    root = logging.getLogger()
    monkeypatch.setattr(root, "level", logging.WARNING)
    root.addHandler(collector)
    try:
        run_unit(FakeDurableContext(), "unit", _work(FakeClock(), 0), floor=0, cap=60)
    finally:
        root.removeHandler(collector)

    assert any(line.startswith("Step unit took") for line in lines)
