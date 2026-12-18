"""Stage-state 403/412 handling, terminal SecretsError handling, and mid-job handovers."""

from __future__ import annotations

import sys
from typing import Any
from unittest.mock import MagicMock

import pytest
from _durable_fakes import FakeClock, FakeDurableContext
from _saas_bucket_fakes import FakeBucket, install_bucket
from _saas_helpers import (
    _DONE,
    FakePipeline,
    FakeRouter,
    FakeStore,
    _evt,
    _handler_boto3,
    install_runtime,
)


def test_stage_exists_handles_403_missing_and_save_stage_preserves_first_on_412(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _runtime
    from _stage_state import load_stage, save_stage, stage_exists

    install_runtime(monkeypatch, FakePipeline(), FakeStore(), request)
    bucket = FakeBucket(missing_code="AccessDenied")
    install_bucket(monkeypatch, bucket)
    _runtime.run(_runtime.open_run("u1"))

    assert _runtime.run(stage_exists("job-1", "searched")) is False
    assert _runtime.run(save_stage("job-1", "searched", {"v": 1})) is True
    assert _runtime.run(stage_exists("job-1", "searched")) is True
    assert _runtime.run(save_stage("job-1", "searched", {"v": 2})) is False
    assert _runtime.run(load_stage("job-1", "searched")) == {"v": 1}


def test_secrets_error_during_lazy_open_is_terminal_without_step_retries(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _failure
    import handler
    from _settings import SecretsError

    install_runtime(monkeypatch, FakePipeline(), FakeStore(), request)
    monkeypatch.setitem(sys.modules, "boto3", _handler_boto3())
    monkeypatch.setattr(handler, "_validate_and_start", lambda _jid, _uid: "not_required")
    monkeypatch.setattr(_failure, "_set_status", MagicMock())

    async def bad_secret(_uid: str) -> None:
        raise SecretsError()

    monkeypatch.setattr(handler, "open_run", bad_secret)
    ctx = FakeDurableContext()

    with pytest.raises(SecretsError):
        handler.handler(_evt("j1", "Run", user_id="u1"), ctx)

    assert ctx._journal["rehydrate_session"]["terminal_error"]["type"] == "SecretsError"


@pytest.mark.parametrize(
    "step_name",
    ["check_upload_sizes", "rehydrate_session", "decide-0", "publish_results"],
)
def test_mid_job_steps_hand_over_when_one_second_remains(
    monkeypatch: pytest.MonkeyPatch, request: Any, step_name: str
) -> None:
    import handler

    pipeline = FakePipeline()
    pipeline.router = FakeRouter([_DONE])
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    monkeypatch.setitem(sys.modules, "boto3", _handler_boto3())
    monkeypatch.setattr(handler, "_validate_and_start", lambda _jid, _uid: "not_required")
    monkeypatch.setattr(handler, "_publish", lambda _jid, _res: None)

    baseline = FakeDurableContext()
    event = _evt("j1", "Run", user_id="u1", doc_paths=["uploads/u1/a.pdf"])
    handler.handler(event, baseline)

    order = [
        "validate_and_start",
        "check_upload_sizes",
        "rehydrate_session",
        "decide-0",
        "publish_results",
    ]
    prior_journal = {name: baseline._journal[name] for name in order[: order.index(step_name)]}

    clock = FakeClock()
    clock.advance(899.0)
    ctx = FakeDurableContext(_journal=prior_journal, clock=clock)

    result = handler.handler(event, ctx)

    assert result["status"] == "blocked"
    assert result["needs"] == []
    assert ctx._journal[step_name].get("handover") is True
    assert clock.invocations >= 2
