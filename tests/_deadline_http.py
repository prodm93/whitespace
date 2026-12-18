"""Real boto3 + trickling HTTP server verification of absolute sync and async step deadlines."""

from __future__ import annotations

import http.server
import time
from typing import Any

import boto3
import pytest
from botocore.config import Config
from botocore.httpsession import URLLib3Session, get_cert_path


class _ThreadingServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _make_handler(
    http_version: str, *, close_conn: bool, trickle: bool
) -> type[http.server.BaseHTTPRequestHandler]:
    class _Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = http_version

        def log_message(self, _message: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            if length:
                self.rfile.read(length)
            if not trickle:
                body = b"{}"
                self.send_response(200)
                self.send_header("Content-Type", "application/x-amz-json-1.0")
                self.send_header("Content-Length", str(len(body)))
                if close_conn:
                    self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                return

            # Send 1 byte at t=0, 1 byte at t=0.6s (< read_timeout=0.9s for cap=1.2s),
            # then pause 2.0s. read_timeout would not fire until t=1.5s, so finishing
            # at ~1.2s proves live sock.shutdown(SHUT_RDWR) on response.fp.raw._sock.
            self.send_response(200)
            self.send_header("Content-Type", "application/x-amz-json-1.0")
            if close_conn or http_version == "HTTP/1.0":
                self.send_header("Connection", "close")
                self.send_header("Content-Length", "3")
                self.end_headers()
                try:
                    self.wfile.write(b"{")
                    self.wfile.flush()
                    time.sleep(0.6)
                    self.wfile.write(b" ")
                    self.wfile.flush()
                    time.sleep(2.0)
                    self.wfile.write(b"}")
                    self.wfile.flush()
                except OSError:
                    return
                return

            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                self.wfile.write(b"1\r\n{\r\n")
                self.wfile.flush()
                time.sleep(0.6)
                self.wfile.write(b"1\r\n \r\n")
                self.wfile.flush()
                time.sleep(2.0)
                self.wfile.write(b"1\r\n}\r\n0\r\n\r\n")
                self.wfile.flush()
            except OSError:
                return

    return _Handler


def _run_update(endpoint: str) -> None:
    from _deadline import boto_config

    resource = boto3.resource(
        "dynamodb",
        region_name="us-east-1",
        endpoint_url=endpoint,
        aws_access_key_id="test",
        aws_secret_access_key="test",
        config=boto_config(),
    )
    resource.Table("jobs").update_item(
        Key={"job_id": "j1"},
        UpdateExpression="SET #st = :st",
        ExpressionAttributeNames={"#st": "status"},
        ExpressionAttributeValues={":st": "completed"},
    )


def _allow_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    import botocore.client
    from conftest import _ORIG_MAKE_API_CALL

    def _loopback_only(self: Any, operation_name: str, api_params: dict[str, Any]) -> Any:
        host = getattr(getattr(self, "_endpoint", None), "host", "")
        if not str(host).startswith("http://127.0.0.1:"):
            raise AssertionError(f"Non-loopback AWS call blocked: {host}")
        return _ORIG_MAKE_API_CALL(self, operation_name, api_params)

    monkeypatch.setattr(botocore.client.BaseClient, "_make_api_call", _loopback_only)


def tls_client(port: int, verify: str | bool = True) -> Any:
    return boto3.client(
        "dynamodb",
        region_name="us-east-1",
        aws_access_key_id="local",
        aws_secret_access_key="local",
        endpoint_url=f"https://127.0.0.1:{port}",
        verify=verify,
        config=Config(
            connect_timeout=5, read_timeout=15, retries={"total_max_attempts": 1}, proxies={}
        ),
    )


def warmed_tls_session(monkeypatch: pytest.MonkeyPatch) -> URLLib3Session:
    """Load the trust bundle before timing the transport."""
    session = URLLib3Session(timeout=(5, 15), proxies={})
    context = session._manager.connection_pool_kw["ssl_context"]
    bundle = get_cert_path(True)
    context.load_verify_locations(bundle)

    def reuse_bundle(cafile: str, capath: str | None = None, cadata: Any = None) -> None:
        assert (cafile, capath, cadata) == (bundle, None, None)

    monkeypatch.setattr(context, "load_verify_locations", reuse_bundle)
    return session
