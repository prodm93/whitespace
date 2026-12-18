"""Pre-connect DNS/connect/pre-send deadline enforcement and narrow socket cleanup."""

from __future__ import annotations

import logging
import socket
import threading
import time
from typing import Any

import _deadline_http as http_test
import pytest
from _durable_fakes import FakeDurableContext


def test_resolver_stall_aborts_before_sending_post_and_controls_succeed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import _budget

    http_test._allow_loopback(monkeypatch)
    hits: list[float] = []
    start = 0.0

    class _CountingHandler(http_test._make_handler("HTTP/1.1", close_conn=True, trickle=False)):
        def do_POST(self) -> None:  # noqa: N802
            hits.append(round(time.monotonic() - start, 3))
            super().do_POST()

    srv = http_test._ThreadingServer(("127.0.0.1", 0), _CountingHandler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    ep = f"http://127.0.0.1:{srv.server_address[1]}"
    orig_getaddrinfo = socket.getaddrinfo
    delay_box = [0.0]

    def _delayed_getaddrinfo(*args: Any, **kwargs: Any) -> Any:
        if args and args[0] == "127.0.0.1" and delay_box[0] > 0.0:
            time.sleep(delay_box[0])
        return orig_getaddrinfo(*args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", _delayed_getaddrinfo)
    try:
        # Fast control before.
        delay_box[0] = 0.0
        hits.clear()
        start = time.monotonic()
        _budget.run_sync_unit(
            FakeDurableContext(),
            "fast_before",
            lambda: http_test._run_update(ep),
            floor=0.0,
            cap=2.0,
        )
        assert len(hits) == 1

        # Delayed resolver exceeding 0.6s grant must time out around 0.6s and send 0 POSTs.
        delay_box[0] = 1.1
        hits.clear()
        start = time.monotonic()
        with pytest.raises(_budget.StageTimeoutError):
            _budget.run_sync_unit(
                FakeDurableContext(),
                "slow_dns",
                lambda: http_test._run_update(ep),
                floor=0.0,
                cap=0.6,
            )
        elapsed = time.monotonic() - start
        assert elapsed < 0.95
        # Wait past the 1.1s background resolver sleep to prove no late POST ever fires.
        time.sleep(0.65)
        assert hits == []

        # Fast control after.
        delay_box[0] = 0.0
        hits.clear()
        start = time.monotonic()
        _budget.run_sync_unit(
            FakeDurableContext(),
            "fast_after",
            lambda: http_test._run_update(ep),
            floor=0.0,
            cap=2.0,
        )
        assert len(hits) == 1
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def test_connect_stall_aborts_before_sending_post(monkeypatch: pytest.MonkeyPatch) -> None:
    import _budget

    http_test._allow_loopback(monkeypatch)
    hits: list[float] = []

    class _CountingHandler(http_test._make_handler("HTTP/1.1", close_conn=True, trickle=False)):
        def do_POST(self) -> None:  # noqa: N802
            hits.append(time.monotonic())
            super().do_POST()

    srv = http_test._ThreadingServer(("127.0.0.1", 0), _CountingHandler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    ep = f"http://127.0.0.1:{srv.server_address[1]}"
    orig_connect = socket.socket.connect

    def _slow_connect(self: socket.socket, address: Any) -> None:
        if (
            isinstance(address, tuple)
            and address[0] == "127.0.0.1"
            and address[1] == srv.server_address[1]
        ):
            time.sleep(0.8)
        orig_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", _slow_connect)
    try:
        with pytest.raises(_budget.StageTimeoutError):
            _budget.run_sync_unit(
                FakeDurableContext(),
                "slow_connect",
                lambda: http_test._run_update(ep),
                floor=0.0,
                cap=0.4,
            )
        time.sleep(0.5)
        assert hits == []
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)


def test_shutdown_connection_logs_unexpected_error_and_releases_remaining_connections(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import _deadline
    import _http_abort

    closed: list[str] = []

    class _BadConn:
        def close(self) -> None:
            raise RuntimeError("unexpected close failure")

    class _GoodConn:
        def close(self) -> None:
            closed.append("good")

    class _OsErrConn:
        def close(self) -> None:
            raise OSError("already closed")

    deadline = _deadline.Deadline(10.0)
    deadline.track_connection(_BadConn())
    deadline.track_connection(_OsErrConn())
    deadline.track_connection(_GoodConn())

    with caplog.at_level(logging.WARNING, logger=_http_abort.__name__):
        deadline.abort()

    assert closed == ["good"]
    assert any(
        "unexpected close failure" in rec.getMessage() or rec.exc_info for rec in caplog.records
    )


def test_post_connect_pre_send_expiry_prevents_http_transmission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import _budget
    import urllib3.connection as uc

    http_test._allow_loopback(monkeypatch)
    hits: list[float] = []

    class _CountingHandler(http_test._make_handler("HTTP/1.1", close_conn=True, trickle=False)):
        def do_POST(self) -> None:  # noqa: N802
            hits.append(time.monotonic())
            super().do_POST()

    srv = http_test._ThreadingServer(("127.0.0.1", 0), _CountingHandler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    ep = f"http://127.0.0.1:{srv.server_address[1]}"
    orig_connect = uc.HTTPConnection.connect

    def _connect_then_expire(self: Any) -> None:
        orig_connect(self)
        time.sleep(0.45)

    monkeypatch.setattr(uc.HTTPConnection, "connect", _connect_then_expire)
    try:
        with pytest.raises(_budget.StageTimeoutError):
            _budget.run_sync_unit(
                FakeDurableContext(),
                "expire_before_send",
                lambda: http_test._run_update(ep),
                floor=0.0,
                cap=0.3,
            )
        assert hits == []
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2.0)
