"""Deadline bounding for synchronous SaaS steps and failure-path handovers."""

from __future__ import annotations

import sys
from typing import Any
from unittest.mock import MagicMock

import pytest
from _durable_fakes import FakeClock, FakeDurableContext
from _saas_helpers import _DONE, FakePipeline, FakeRouter, FakeStore, _evt, install_runtime


def test_preflight_overrun_times_out_and_cleanup_hands_over(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _budget
    import _failure
    import handler

    pipeline = FakePipeline()
    pipeline.router = FakeRouter([_DONE])
    install_runtime(monkeypatch, pipeline, FakeStore(), request)

    clock = FakeClock()
    # 151 seconds remaining: 151 - 90 reserve = 61 seconds granted.
    clock.advance(900.0 - 151.0)
    ctx = FakeDurableContext(clock=clock)

    client_configs: list[Any] = []
    head_calls: list[str] = []

    def slow_head(**kwargs: Any) -> dict[str, Any]:
        head_calls.append(str(kwargs["Key"]))
        clock.advance(150.0)
        return {"ContentLength": 10, "ETag": '"e"'}

    s3 = MagicMock()
    s3.head_object.side_effect = slow_head
    boto3 = MagicMock()

    def make_client(service: str, **kwargs: Any) -> Any:
        if service == "s3":
            client_configs.append(kwargs.get("config"))
            return s3
        return MagicMock()

    boto3.client.side_effect = make_client
    monkeypatch.setitem(sys.modules, "boto3", boto3)
    monkeypatch.setattr(handler, "_validate_and_start", lambda _jid, _uid: "required")
    monkeypatch.setattr(handler, "_validate_usage_config", lambda: None)

    cleanup_remaining: list[float] = []
    status_remaining: list[float] = []
    monkeypatch.setattr(
        _failure,
        "_cleanup_reservation",
        lambda _uid, _jid: cleanup_remaining.append(
            ctx.lambda_context.get_remaining_time_in_millis() / 1000.0
        ),
    )
    monkeypatch.setattr(
        _failure,
        "_set_status",
        lambda _jid, _st, error=None: status_remaining.append(
            ctx.lambda_context.get_remaining_time_in_millis() / 1000.0
        ),
    )

    event = _evt(
        "j1",
        "Analyse",
        user_id="u1",
        doc_paths=["uploads/u1/a.pdf", "uploads/u1/b.pdf"],
    )
    with pytest.raises(_budget.StageTimeoutError):
        handler.handler(event, ctx)

    # Second upload key must not even start after deadline overrun.
    assert head_calls == ["uploads/u1/a.pdf"]
    assert client_configs and client_configs[0] is not None
    assert client_configs[0].retries.get("total_max_attempts") == 1
    assert client_configs[0].connect_timeout + client_configs[0].read_timeout <= 61.0

    # Failure cleanup and status write must hand over instead of running with 1s left.
    assert len(cleanup_remaining) == 1
    assert cleanup_remaining[0] >= 120.0
    assert len(status_remaining) == 1
    assert status_remaining[0] >= 120.0
    assert ctx._journal["cleanup_reservation"].get("handover") is True


def test_preflight_error_at_one_second_remaining_hands_over_cleanup_and_status(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _failure
    import handler

    pipeline = FakePipeline()
    install_runtime(monkeypatch, pipeline, FakeStore(), request)

    clock = FakeClock()
    clock.advance(900.0 - 151.0)
    ctx = FakeDurableContext(clock=clock)

    def failing_head(**_kwargs: Any) -> dict[str, Any]:
        clock.advance(150.0)
        raise RuntimeError("s3 down")

    boto3 = MagicMock()
    boto3.client.return_value.head_object.side_effect = failing_head
    monkeypatch.setitem(sys.modules, "boto3", boto3)
    monkeypatch.setattr(handler, "_validate_and_start", lambda _jid, _uid: "required")
    monkeypatch.setattr(handler, "_validate_usage_config", lambda: None)

    cleanup_remaining: list[float] = []
    status_remaining: list[float] = []
    monkeypatch.setattr(
        _failure,
        "_cleanup_reservation",
        lambda _uid, _jid: cleanup_remaining.append(
            ctx.lambda_context.get_remaining_time_in_millis() / 1000.0
        ),
    )
    monkeypatch.setattr(
        _failure,
        "_set_status",
        lambda _jid, _st, error=None: status_remaining.append(
            ctx.lambda_context.get_remaining_time_in_millis() / 1000.0
        ),
    )

    event = _evt("j1", "Analyse", user_id="u1", doc_paths=["uploads/u1/a.pdf"])
    with pytest.raises(RuntimeError, match="s3 down"):
        handler.handler(event, ctx)

    assert len(cleanup_remaining) == 1
    assert cleanup_remaining[0] >= 120.0
    assert len(status_remaining) == 1
    assert status_remaining[0] >= 120.0
    assert ctx._journal["cleanup_reservation"].get("handover") is True


def test_expired_reservation_error_hands_over_cleanup_and_status(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _failure
    import handler
    from _reservation_state import ReservationStateError

    pipeline = FakePipeline()
    install_runtime(monkeypatch, pipeline, FakeStore(), request)

    clock = FakeClock()
    clock.advance(900.0 - 151.0)
    ctx = FakeDurableContext(clock=clock)

    def slow_expired(_jid: str, _uid: str) -> str:
        # Finishes within its 61s grant, leaving 11s above reserve (< 30s SHORT_FLOOR_SECONDS).
        clock.advance(50.0)
        return "owned_expired"

    monkeypatch.setattr(handler, "_validate_and_start", slow_expired)

    cleanup_remaining: list[float] = []
    status_remaining: list[float] = []
    monkeypatch.setattr(
        _failure,
        "_cleanup_reservation",
        lambda _uid, _jid: cleanup_remaining.append(
            ctx.lambda_context.get_remaining_time_in_millis() / 1000.0
        ),
    )
    monkeypatch.setattr(
        _failure,
        "_set_status",
        lambda _jid, _st, error=None: status_remaining.append(
            ctx.lambda_context.get_remaining_time_in_millis() / 1000.0
        ),
    )

    with pytest.raises(ReservationStateError):
        handler.handler(_evt("j1", "Analyse", user_id="u1"), ctx)

    assert len(cleanup_remaining) == 1
    assert cleanup_remaining[0] >= 120.0
    assert len(status_remaining) == 1
    assert status_remaining[0] >= 120.0
    assert ctx._journal["cleanup_expired_reservation"].get("handover") is True
