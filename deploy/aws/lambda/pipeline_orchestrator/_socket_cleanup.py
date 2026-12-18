"""Best-effort release of active HTTP transports and their wrappers."""

import http.client
import logging
import socket
from typing import Any

logger = logging.getLogger(__name__)

_EXPECTED_CLOSE_ERRORS = (OSError, ValueError, http.client.HTTPException)


def _live_sockets(obj: Any) -> list[Any]:
    paths = (
        ("sock",),
        ("_connection", "sock"),
        ("fp", "raw", "_sock"),
        ("_fp", "raw", "_sock"),
        ("_fp", "fp", "raw", "_sock"),
    )
    sockets: dict[int, Any] = {}
    if isinstance(obj, socket.socket):
        sockets[id(obj)] = obj
    for path in paths:
        sock = obj
        try:
            for attribute in path:
                sock = getattr(sock, attribute, None)
        except Exception:
            logger.warning("Cannot inspect socket path %s", ".".join(path), exc_info=True)
            continue
        if sock is not None:
            sockets[id(sock)] = sock
    return list(sockets.values())


def _release(obj: Any, operation: str, *args: int) -> None:
    try:
        method = getattr(obj, operation, None)
        if callable(method):
            method(*args)
    except _EXPECTED_CLOSE_ERRORS:
        return
    except Exception:
        logger.warning("Unexpected %s error on %s", operation, type(obj).__name__, exc_info=True)


def shutdown_connection(obj: Any) -> None:
    """Attempt each release even when a different socket or wrapper is broken."""
    for sock in _live_sockets(obj):
        _release(sock, "shutdown", socket.SHUT_RDWR)
        _release(sock, "close")
    if not isinstance(obj, socket.socket):
        _release(obj, "close")
