"""Active urllib3 DNS, connect, send, and response abort hooks for bounded AWS SDK calls."""

from __future__ import annotations

import contextlib
import contextvars
import socket
import threading
from typing import Any

from _socket_cleanup import shutdown_connection

from whitespace.timebox import TimeBoxExceeded, call_within_sync

_HOOK_LOCK = threading.Lock()
_HOOK_INSTALLED = False


def _check_active(active: Any) -> float:
    left = float(active.left())
    if active.aborted or left <= 0.0:
        if not active.aborted:
            active.abort()
        raise TimeBoxExceeded(0.0)
    return left


def _resolve_bounded(host: str, port: int, family: socket.AddressFamily, active: Any) -> list[Any]:
    return list(
        call_within_sync(
            lambda: socket.getaddrinfo(host, port, family, socket.SOCK_STREAM),
            active.left,
            is_aborted=lambda: bool(active.aborted),
            on_timeout=lambda: None if active.aborted else active.abort(),
        )
    )


def _connect_bounded(
    urllib3_conn: Any,
    address: tuple[str, int],
    timeout: Any,
    source_address: tuple[str, int] | None,
    socket_options: Any,
    active: Any,
) -> socket.socket:
    from urllib3.exceptions import LocationParseError

    host, port = address
    host = host.strip("[]") if host.startswith("[") else host
    try:
        host.encode("idna")
    except UnicodeError:
        raise LocationParseError(f"'{host}', label empty or too long") from None
    records = _resolve_bounded(host, port, urllib3_conn.allowed_gai_family(), active)
    err: OSError | None = None
    for af, socktype, proto, _canonname, sa in records:
        _check_active(active)
        sock: socket.socket | None = None
        try:
            sock = socket.socket(af, socktype, proto)
            urllib3_conn._set_socket_options(sock, socket_options)
            active.track_connection(sock)
            if source_address:
                sock.bind(source_address)
            left = _check_active(active)
            is_default = timeout is urllib3_conn._DEFAULT_TIMEOUT or timeout is None
            eff = left if is_default else min(float(timeout), left)
            if eff <= 0.0:
                raise TimeBoxExceeded(0.0)
            sock.settimeout(eff)
            sock.connect(sa)
            sock.settimeout(min(eff, _check_active(active)))
            return sock
        except TimeBoxExceeded:
            if sock is not None:
                shutdown_connection(sock)
            raise
        except OSError as exc:
            err = exc
            if sock is not None:
                shutdown_connection(sock)
            _check_active(active)
    if err is not None:
        raise err
    raise OSError("getaddrinfo returns an empty list")


def install_urllib3_hook(deadline_var: contextvars.ContextVar[Any]) -> None:
    """Wrap urllib3 connect, send, and request hooks once to enforce active step deadlines."""
    global _HOOK_INSTALLED
    if _HOOK_INSTALLED:
        return
    with _HOOK_LOCK:
        if _HOOK_INSTALLED:
            return
        from urllib3 import connection as connection_module
        from urllib3.connection import HTTPConnection
        from urllib3.connectionpool import HTTPConnectionPool
        from urllib3.util import connection as urllib3_conn
        from urllib3.util import ssl_ as urllib3_ssl

        orig_verify = connection_module._ssl_wrap_socket_and_match_hostname
        orig_wrap = urllib3_ssl._ssl_wrap_socket_impl
        orig_create = urllib3_conn.create_connection
        orig_send = HTTPConnection.send
        orig_make_request = HTTPConnectionPool._make_request

        def _bounded_create(
            address: tuple[str, int],
            timeout: Any = urllib3_conn._DEFAULT_TIMEOUT,
            source_address: tuple[str, int] | None = None,
            socket_options: Any = None,
        ) -> socket.socket:
            active = deadline_var.get()
            if active is None:
                return orig_create(address, timeout, source_address, socket_options)
            return _connect_bounded(
                urllib3_conn, address, timeout, source_address, socket_options, active
            )

        def _bounded_verify(*args: Any, **kwargs: Any) -> Any:
            active = deadline_var.get()
            if active is None:
                return orig_verify(*args, **kwargs)
            # Loading local trust roots can block before the socket starts its handshake.
            context = contextvars.copy_context()
            return call_within_sync(
                lambda: context.run(orig_verify, *args, **kwargs),
                active.left,
                is_aborted=lambda: bool(active.aborted),
                on_timeout=active.abort,
            )

        def _bounded_wrap(
            sock: Any, ssl_context: Any, tls_in_tls: bool, server_hostname: str | None = None
        ) -> Any:
            active = deadline_var.get()
            if active is None:
                return orig_wrap(sock, ssl_context, tls_in_tls, server_hostname)
            left = _check_active(active)
            sock.settimeout(min(sock.gettimeout() or left, left))
            if tls_in_tls:
                # The proxy tunnel keeps the outer socket as the transport.
                wrapped = orig_wrap(sock, ssl_context, tls_in_tls, server_hostname)
                _check_active(active)
                return wrapped
            wrapped = ssl_context.wrap_socket(
                sock, server_hostname=server_hostname, do_handshake_on_connect=False
            )
            with contextlib.ExitStack() as cleanup:
                cleanup.callback(shutdown_connection, wrapped)
                active.track_connection(wrapped)
                left = _check_active(active)
                wrapped.settimeout(min(wrapped.gettimeout() or left, left))
                try:
                    wrapped.do_handshake()
                finally:
                    _check_active(active)
                cleanup.pop_all()
                return wrapped

        def _bounded_send(conn: Any, data: Any) -> Any:
            active = deadline_var.get()
            if active is not None:
                _check_active(active)
                if conn.sock is None and conn.auto_open:
                    conn.connect()
                left = _check_active(active)
                active.track_connection(conn)
                if conn.sock is not None:
                    with contextlib.suppress(OSError):
                        conn.sock.settimeout(left)
            out = orig_send(conn, data)
            if active is not None and active.aborted:
                shutdown_connection(conn)
                raise TimeBoxExceeded(0.0)
            return out

        def _bounded_make_request(pool: Any, conn: Any, *args: Any, **kwargs: Any) -> Any:
            active = deadline_var.get()
            if active is not None:
                _check_active(active)
                active.track_connection(conn)
            response = orig_make_request(pool, conn, *args, **kwargs)
            if active is not None:
                active.track_connection(response)
                if active.aborted:
                    shutdown_connection(response)
                    shutdown_connection(conn)
                    raise TimeBoxExceeded(0.0)
            return response

        connection_module._ssl_wrap_socket_and_match_hostname = _bounded_verify
        urllib3_ssl._ssl_wrap_socket_impl = _bounded_wrap
        urllib3_conn.create_connection = _bounded_create  # type: ignore[assignment]
        HTTPConnection.send = _bounded_send  # type: ignore[method-assign]
        HTTPConnectionPool._make_request = _bounded_make_request  # type: ignore[method-assign]
        _HOOK_INSTALLED = True
