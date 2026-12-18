"""The active socket stays cancellable through TLS and independent cleanup failures."""

import socket
import ssl
import subprocess
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import _deadline_http as http_test
import pytest
from botocore.awsrequest import AWSRequest
from botocore.exceptions import BotoCoreError
from conftest import _ORIG_MAKE_API_CALL

from whitespace.timebox import TimeBoxExceeded


@pytest.mark.parametrize("delay", [0.0, 0.46])
def test_silent_tls_shares_tcp_deadline(monkeypatch: pytest.MonkeyPatch, delay: float) -> None:
    import _deadline

    with socket.socket() as server, closing(http_test.warmed_tls_session(monkeypatch)) as session:
        server.bind(("127.0.0.1", 0))
        server.listen()
        url = f"https://127.0.0.1:{server.getsockname()[1]}/"
        request = AWSRequest(method="POST", url=url).prepare()
        connect = socket.socket.connect

        def slow_connect(sock: socket.socket, addr: Any) -> None:
            assert addr == server.getsockname()
            time.sleep(max(0.0, start + delay - time.monotonic()))
            connect(sock, addr)

        monkeypatch.setattr(socket.socket, "connect", slow_connect)
        # Abort can close the socket between handshake entry and the first wire byte.
        with patch.object(
            ssl.SSLSocket, "do_handshake", autospec=True, side_effect=ssl.SSLSocket.do_handshake
        ) as handshake:
            start = time.monotonic()
            deadline = _deadline.Deadline(0.65)
            with (
                pytest.raises((BotoCoreError, TimeBoxExceeded, OSError)),
                _deadline.use_deadline(deadline, enforce_wall_clock=True),
            ):
                session.send(request)
            elapsed = time.monotonic() - start
        handshake.assert_called_once()
        assert 0.55 < elapsed < 0.95
        assert deadline.aborted


def test_verified_tls_succeeds(tmp_path: Path) -> None:
    import _deadline

    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    handler = http_test._make_handler("HTTP/1.1", close_conn=True, trickle=False)
    with http_test._ThreadingServer(("127.0.0.1", 0), handler) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = http_test.tls_client(server.server_port, str(cert))
            with _deadline.use_deadline(_deadline.Deadline(2), enforce_wall_clock=True):
                result = _ORIG_MAKE_API_CALL(client, "ListTables", {})
            assert result["ResponseMetadata"]["HTTPStatusCode"] == 200
        finally:
            server.shutdown()
            thread.join(timeout=2)


@pytest.mark.parametrize("failures", range(1, 8))
def test_cleanup_attempts_every_release(failures: int, caplog: pytest.LogCaptureFixture) -> None:
    import _deadline

    deadline = _deadline.Deadline(2)
    wrapper = Mock(spec=["sock", "close"])
    good = Mock(spec=["close"])
    actions = [wrapper.sock.shutdown, wrapper.sock.close, wrapper.close]
    for i, action in enumerate(actions):
        if failures & (1 << i):
            action.side_effect = RuntimeError(f"failure {i}")
    deadline.track_connection(wrapper)
    deadline.track_connection(good)
    deadline.abort()
    good.close.assert_called_once()
    for i, action in enumerate(actions):
        action.assert_called_once()
        if failures & (1 << i):
            assert f"failure {i}" in caplog.text


@pytest.mark.parametrize("broken_path", [False, True])
def test_socket_lookup_failure_is_isolated(
    broken_path: bool, caplog: pytest.LogCaptureFixture
) -> None:
    import _deadline

    healthy = Mock(spec=["shutdown", "close"])
    closed = Mock()

    class Broken:
        @property
        def shutdown(self) -> Any:
            raise RuntimeError("shutdown lookup")

        def close(self) -> None:
            closed("nested")

    class Wrapper:
        _connection = Mock(sock=healthy)

        @property
        def sock(self) -> Broken:
            if broken_path:
                raise RuntimeError("socket lookup")
            return Broken()

        def close(self) -> None:
            closed("wrapper")

    deadline = _deadline.Deadline(1)
    deadline.track_connection(Wrapper())
    deadline.abort()
    healthy.shutdown.assert_called_once_with(socket.SHUT_RDWR)
    healthy.close.assert_called_once()
    closed.assert_any_call("wrapper")
    if broken_path:
        assert "socket lookup" in caplog.text
    else:
        closed.assert_any_call("nested")
        assert "shutdown lookup" in caplog.text


@pytest.mark.parametrize("wall_timer", [True, False])
def test_stalled_certificate_load_cannot_start_a_late_handshake(
    monkeypatch: pytest.MonkeyPatch, wall_timer: bool
) -> None:
    import _deadline

    release = threading.Event()
    loaders: list[threading.Thread] = []
    load = ssl.SSLContext.load_verify_locations

    def stalled(ctx: ssl.SSLContext, *args: Any, **kwargs: Any) -> None:
        loaders.append(threading.current_thread())
        release.wait(2)
        load(ctx, *args, **kwargs)

    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        client = http_test.tls_client(server.getsockname()[1])
        monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", stalled)
        handshake = Mock(side_effect=AssertionError("TLS started after the deadline"))
        monkeypatch.setattr(ssl.SSLSocket, "do_handshake", handshake)
        deadline = _deadline.Deadline(0.65)
        start = time.monotonic()
        try:
            with (
                pytest.raises((BotoCoreError, TimeBoxExceeded, OSError)),
                _deadline.use_deadline(deadline, enforce_wall_clock=wall_timer),
            ):
                _ORIG_MAKE_API_CALL(client, "ListTables", {})
            assert 0.55 < time.monotonic() - start < 0.95
            assert deadline.aborted and len(loaders) == 1
            server.settimeout(1)
            with server.accept()[0] as peer:
                peer.settimeout(1)
                assert peer.recv(1) == b""
        finally:
            release.set()
            for worker in loaders:
                if worker is not threading.current_thread():
                    worker.join(timeout=2)
                    assert not worker.is_alive()
        handshake.assert_not_called()
