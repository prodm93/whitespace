"""Real boto3 + trickling HTTP server verification of absolute sync and async step deadlines."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from _deadline_http import _allow_loopback, _make_handler, _run_update, _ThreadingServer
from _durable_fakes import FakeClock, FakeDurableContext


@pytest.mark.parametrize(
    ("http_version", "close_conn"),
    [("HTTP/1.0", True), ("HTTP/1.1", True), ("HTTP/1.1", False)],
)
def test_real_boto3_stalled_http_body_aborts_live_socket_before_next_chunk(
    monkeypatch: pytest.MonkeyPatch, http_version: str, close_conn: bool
) -> None:
    import _budget

    _allow_loopback(monkeypatch)
    fast_srv = _ThreadingServer(
        ("127.0.0.1", 0), _make_handler(http_version, close_conn=close_conn, trickle=False)
    )
    slow_srv = _ThreadingServer(
        ("127.0.0.1", 0), _make_handler(http_version, close_conn=close_conn, trickle=True)
    )
    t_fast = threading.Thread(target=fast_srv.serve_forever, daemon=True)
    t_slow = threading.Thread(target=slow_srv.serve_forever, daemon=True)
    t_fast.start()
    t_slow.start()
    try:
        fast_ep = f"http://127.0.0.1:{fast_srv.server_address[1]}"
        _budget.run_sync_unit(
            FakeDurableContext(), "fast_status", lambda: _run_update(fast_ep), floor=0.0, cap=2.0
        )

        # With cap=1.2s (read_timeout=0.9s), chunk 2 arrives at 0.6s and chunk 3 pauses 2.0s.
        # read_timeout would fire at 1.5s; aborting strictly < 1.4s proves live socket shutdown.
        slow_ep = f"http://127.0.0.1:{slow_srv.server_address[1]}"
        started = time.monotonic()
        with pytest.raises(_budget.StageTimeoutError):
            _budget.run_sync_unit(
                FakeDurableContext(),
                "slow_status",
                lambda: _run_update(slow_ep),
                floor=0.0,
                cap=1.2,
            )
        elapsed = time.monotonic() - started
        assert 1.05 <= elapsed <= 1.45
    finally:
        fast_srv.shutdown()
        slow_srv.shutdown()
        fast_srv.server_close()
        slow_srv.server_close()
        t_fast.join(timeout=2.0)
        t_slow.join(timeout=2.0)


def test_sync_unit_rejects_normal_return_after_deadline_elapsed() -> None:
    import _budget

    clock = FakeClock()
    clock.advance(900.0 - 130.0)
    ctx = FakeDurableContext(clock=clock)

    def overrun() -> str:
        clock.advance(45.0)
        return "too-late"

    with pytest.raises(_budget.StageTimeoutError):
        _budget.run_sync_unit(ctx, "late_return", overrun)


@pytest.mark.parametrize("swallow", [False, True])
def test_async_boxed_classifies_socket_abort_as_stage_timeout(
    monkeypatch: pytest.MonkeyPatch, request: Any, swallow: bool
) -> None:
    import _budget
    from _saas_helpers import FakePipeline, FakeStore, install_runtime

    install_runtime(monkeypatch, FakePipeline(), FakeStore(), request)

    async def action(deadline: Any) -> dict[str, Any]:
        deadline.abort()
        if swallow:
            return {"failed": True}
        raise OSError("socket shut down by deadline")

    ctx = FakeDurableContext()
    with pytest.raises(_budget.StageTimeoutError):
        _budget.run_unit(ctx, "boxed_abort", action, floor=0.0, cap=5.0)
    assert ctx._journal["boxed_abort"] == {"timed_out": True}
