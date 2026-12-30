"""Single-step time boxes, synchronous step bounding, and invocation handovers."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Coroutine
from typing import Any

from _connection import GraphUnavailableError, ReopenTimeout
from _deadline import (
    MAX_HANDOVERS,
    MAX_SLICES,
    SHORT_FLOOR_SECONDS,
    SLICE_FLOOR_SECONDS,
    SLICE_SECONDS,
    STEP_ATTEMPTS,
    UNIT_SECONDS,
    Deadline,
    HandoverError,
    NoProgressError,
    StageTimeoutError,
    deadline_for,
    grant,
    is_boto_timeout,
    remaining,
    use_deadline,
)
from _deadline import OPEN_FLOOR_SECONDS as OPEN_FLOOR_SECONDS
from _deadline import RESERVE_SECONDS as RESERVE_SECONDS
from _deadline import WRITE_SECONDS as WRITE_SECONDS
from _runtime import run
from _settings import SecretsError
from aws_durable_execution_sdk_python import DurableContext
from aws_durable_execution_sdk_python.config import Duration, StepConfig
from aws_durable_execution_sdk_python.retries import RetryStrategyConfig, create_retry_strategy

from whitespace.timebox import TimeBoxExceeded, within

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

_AGAIN = "Try again; if this happens again, report it as a fault."

Action = Callable[[Deadline], Coroutine[Any, Any, dict[str, Any]]]


def _step_config() -> StepConfig:
    return StepConfig(
        retry_strategy=create_retry_strategy(RetryStrategyConfig(max_attempts=STEP_ATTEMPTS))
    )


def _run_with_handover(
    context: DurableContext, name: str, body: Callable[[Any], dict[str, Any]]
) -> dict[str, Any]:
    result: dict[str, Any] = context.step(body, name=name, config=_step_config())
    handovers = 0
    while result.get("handover"):
        handovers += 1
        if handovers > MAX_HANDOVERS:
            raise HandoverError(
                f"The step {name!r} could not start in the time that was left, {handovers} "
                f"times in a row. {_AGAIN}"
            )
        seconds = 1 if handovers == 1 else int(result["remaining"]) + 5
        context.wait(Duration.from_seconds(seconds), name=f"{name}_handover{handovers}")
        result = context.step(body, name=f"{name}_again{handovers}", config=_step_config())
    if result.get("timed_out"):
        raise StageTimeoutError(f"The step {name!r} took too long and was stopped. {_AGAIN}")
    terminal = result.get("terminal_error")
    if isinstance(terminal, dict):
        kind, msg = terminal.get("type"), str(terminal.get("message", ""))
        if kind == "SecretsError":
            raise SecretsError()
        if kind == "GraphUnavailableError":
            raise GraphUnavailableError(msg)
    return result


def run_sync_unit(
    context: DurableContext,
    name: str,
    fn: Callable[[], Any],
    *,
    floor: float = SHORT_FLOOR_SECONDS,
    cap: float | None = None,
) -> Any:
    """Run a synchronous external step bounded by the remaining-time and handover contract."""

    def body(_step: Any) -> dict[str, Any]:
        seconds = grant(context, floor, cap)
        if seconds is None:
            return {"handover": True, "remaining": remaining(context)}
        deadline = deadline_for(context, seconds, step_name=name)
        started = time.monotonic()
        with use_deadline(deadline, enforce_wall_clock=True):
            try:
                value = fn()
            except TimeBoxExceeded:
                logger.error("Step %s passed its time box of %.0f seconds", name, seconds)
                return {"timed_out": True}
            except Exception as exc:
                if deadline.aborted or (is_boto_timeout(exc) and deadline.left() <= 0.0):
                    logger.error("Step %s timed out after %.0f seconds", name, seconds)
                    return {"timed_out": True}
                raise
        if deadline.aborted or deadline.left() <= 0.0:
            logger.error("Step %s exceeded its time box of %.0f seconds", name, seconds)
            return {"timed_out": True}
        logger.info("Step %s took %.1f seconds", name, time.monotonic() - started)
        return {"value": value}

    return _run_with_handover(context, name, body)["value"]


def run_unit(
    context: DurableContext,
    name: str,
    action: Action,
    *,
    floor: float = UNIT_SECONDS,
    cap: float | None = None,
) -> dict[str, Any]:
    """Run ``action`` in one durable step, handing over first when too little time is left."""

    def body(_step: Any) -> dict[str, Any]:
        seconds = grant(context, floor, cap)
        if seconds is None:
            return {"handover": True, "remaining": remaining(context)}
        try:
            return run(_boxed(context, name, action, floor, cap), reopen_seconds=seconds)
        except ReopenTimeout:
            logger.warning("Step %s: opening the run again passed %.0f seconds", name, seconds)
            return {"handover": True, "remaining": remaining(context)}
        except (SecretsError, GraphUnavailableError) as exc:
            return {"terminal_error": {"type": type(exc).__name__, "message": str(exc)}}

    return _run_with_handover(context, name, body)


async def _boxed(
    context: DurableContext, name: str, action: Action, floor: float, cap: float | None
) -> dict[str, Any]:
    """Re-check remaining time after any open/reopen, then run ``action`` inside its time box."""
    seconds = grant(context, floor, cap)
    if seconds is None:
        return {"handover": True, "remaining": remaining(context)}
    deadline = deadline_for(context, seconds, step_name=name)
    started = time.monotonic()
    with use_deadline(deadline, enforce_wall_clock=True):
        try:
            result = await within(action(deadline), seconds)
        except TimeBoxExceeded:
            logger.error("Step %s passed its time box of %.0f seconds", name, seconds)
            return {"timed_out": True}
        except Exception as exc:
            if deadline.aborted or (is_boto_timeout(exc) and deadline.left() <= 0.0):
                logger.error("Step %s timed out after %.0f seconds", name, seconds)
                return {"timed_out": True}
            raise
    if deadline.aborted:
        logger.error("Step %s aborted at its time box of %.0f seconds", name, seconds)
        return {"timed_out": True}
    logger.info("Step %s took %.1f seconds", name, time.monotonic() - started)
    return result


def run_stage(context: DurableContext, name: str, action: Action) -> dict[str, Any]:
    """A whole stage in one step; its time box is the step's."""
    return run_unit(context, name, action)


SliceAction = Callable[[dict[str, Any] | None, Deadline], Coroutine[Any, Any, dict[str, Any]]]


def run_slices(context: DurableContext, name: str, action: SliceAction) -> list[dict[str, Any]]:
    """Steps ``<name>_1``, ``<name>_2``, ... until one is ``done``; every result in order."""
    results: list[dict[str, Any]] = []
    before: dict[str, Any] | None = None
    stalls = 0
    for number in range(1, MAX_SLICES + 1):
        result = run_unit(
            context,
            f"{name}_{number}",
            (lambda deadline, b=before: action(b, deadline)),
            floor=SLICE_FLOOR_SECONDS,
            cap=SLICE_SECONDS,
        )
        results.append(result)
        if result["done"]:
            return results
        given = before["next"] if before is not None else 0
        stalls = stalls + 1 if result["next"] == given else 0
        if stalls >= 2:
            logger.error("Step %s made no progress twice at %s", name, given)
            raise NoProgressError(f"The step {name!r} stopped making progress. {_AGAIN}")
        before = result
    raise NoProgressError(f"The step {name!r} did not end after {MAX_SLICES} parts. {_AGAIN}")
