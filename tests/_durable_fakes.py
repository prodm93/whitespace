"""A fake durable context with a fake invocation clock, and stubs of the SDK's config and
retries modules."""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass, field
from typing import Any


@dataclass
class _FakeStepContext:
    name: str = ""


class FakeClock:
    """The remaining time of a fake invocation of 900 seconds; actions move it forward."""

    def __init__(self) -> None:
        self.used = 0.0
        self.invocations = 1

    def advance(self, seconds: float) -> None:
        self.used += seconds

    def remaining(self) -> float:
        return 900.0 - self.used

    def new_invocation(self) -> None:
        self.used = 0.0
        self.invocations += 1

    def get_remaining_time_in_millis(self) -> int:
        return int(self.remaining() * 1000)


@dataclass
class FakeDurableContext:
    """Records steps and waits by name; a saved result is returned again on replay.

    With a ``clock``, ``lambda_context`` reads its remaining time. A wait starts a new
    invocation, except a wait named in ``complete_at_once`` whose seconds fit in the time
    left: that one returns with the clock unchanged. ``wait_for_callback`` raises.
    """

    _journal: dict[str, Any] = field(default_factory=dict)
    step_calls: list[str] = field(default_factory=list)
    clock: FakeClock | None = None
    complete_at_once: set[str] = field(default_factory=set)
    waits: list[tuple[str, int]] = field(default_factory=list)
    configs: dict[str, Any] = field(default_factory=dict)
    started_with: dict[str, float] = field(default_factory=dict)

    @property
    def lambda_context(self) -> FakeClock | None:
        return self.clock

    def step(self, fn: Any, *, name: str, config: Any = None) -> Any:
        self.step_calls.append(name)
        self.configs[name] = config
        if name in self._journal:
            return self._journal[name]
        if self.clock is not None:
            self.started_with[name] = self.clock.remaining()
        result = fn(_FakeStepContext(name=name))
        self._journal[name] = result
        return result

    def wait(self, duration: Any, *, name: str) -> None:
        seconds = int(duration.seconds)
        self.waits.append((name, seconds))
        if name in self._journal:
            return
        self._journal[name] = True
        if self.clock is None:
            return
        if name in self.complete_at_once and seconds <= self.clock.remaining():
            return
        self.clock.new_invocation()

    def wait_for_callback(self, *_a: Any, **_kw: Any) -> None:
        raise AssertionError("wait_for_callback must not be called")


@dataclass
class _Duration:
    seconds: int

    @classmethod
    def from_seconds(cls, seconds: float) -> _Duration:
        return cls(int(seconds))


@dataclass
class _StepConfig:
    retry_strategy: Any = None


@dataclass
class _RetryStrategyConfig:
    max_attempts: int = 6


def _create_retry_strategy(config: _RetryStrategyConfig) -> Any:
    return ("retry", config.max_attempts)


def _sdk_modules() -> dict[str, types.ModuleType]:
    root = types.ModuleType("aws_durable_execution_sdk_python")
    root.DurableContext = FakeDurableContext  # type: ignore[attr-defined]
    root.durable_execution = lambda fn: fn  # type: ignore[attr-defined]
    config = types.ModuleType("aws_durable_execution_sdk_python.config")
    config.Duration = _Duration  # type: ignore[attr-defined]
    config.StepConfig = _StepConfig  # type: ignore[attr-defined]
    retries = types.ModuleType("aws_durable_execution_sdk_python.retries")
    retries.RetryStrategyConfig = _RetryStrategyConfig  # type: ignore[attr-defined]
    retries.create_retry_strategy = _create_retry_strategy  # type: ignore[attr-defined]
    return {
        "aws_durable_execution_sdk_python": root,
        "aws_durable_execution_sdk_python.config": config,
        "aws_durable_execution_sdk_python.retries": retries,
    }


_SDK_BOUND_MODULES = (
    "handler",
    "_budget",
    "_dispatch",
    "_gap_step",
    "_ideation_step",
    "_ideation_retrieval_step",
)


def install_sdk_stubs(monkeypatch: Any) -> None:
    """Install scoped durable-SDK stubs via ``monkeypatch`` for deterministic unit tests."""
    stubs = _sdk_modules()
    for name, module in stubs.items():
        monkeypatch.setitem(sys.modules, name, module)
    budget = sys.modules.get("_budget")
    config_mod = stubs["aws_durable_execution_sdk_python.config"]
    if budget is not None and getattr(budget, "StepConfig", None) is not config_mod.StepConfig:
        for mod_name in _SDK_BOUND_MODULES:
            monkeypatch.delitem(sys.modules, mod_name, raising=False)
