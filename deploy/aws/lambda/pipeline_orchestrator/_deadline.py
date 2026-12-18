"""Remaining-time budgets, shared step deadlines, and bounded AWS SDK client configs."""

from __future__ import annotations

import contextlib
import contextvars
import logging
import math
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

from _http_abort import install_urllib3_hook, shutdown_connection

from whitespace.timebox import TimeBoxExceeded

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

RESERVE_SECONDS = 90.0
UNIT_SECONDS = 600.0
SLICE_SECONDS = 240.0
SLICE_FLOOR_SECONDS = 60.0
OPEN_FLOOR_SECONDS = 120.0
SHORT_FLOOR_SECONDS = 30.0
WRITE_SECONDS = 30.0
MAX_HANDOVERS = 2
MAX_SLICES = 2000
STEP_ATTEMPTS = 3

_DEFAULT_CONNECT_TIMEOUT = 5.0
_DEFAULT_READ_TIMEOUT = 15.0

_CURRENT_DEADLINE: contextvars.ContextVar[Deadline | None] = contextvars.ContextVar(
    "pipeline_step_deadline", default=None
)


class StageTimeoutError(Exception):
    """A step's whole action passed its time box. It is not tried again."""


class HandoverError(Exception):
    """Too many handovers in a row: a floor is larger than a fresh invocation gives."""


class NoProgressError(Exception):
    """A slice loop stopped moving its cursor, or passed its slice limit."""


class Deadline:
    """The moment by which a step's whole action must end."""

    def __init__(
        self,
        seconds: float,
        clock: Callable[[], float] = time.monotonic,
        remaining_fn: Callable[[], float] | None = None,
        step_name: str = "",
    ) -> None:
        self._clock = clock
        self._end = clock() + seconds
        self._remaining_fn = remaining_fn
        self.step_name = step_name
        self._lock = threading.Lock()
        self._conns: set[Any] = set()
        self._aborted = False

    @property
    def aborted(self) -> bool:
        with self._lock:
            return self._aborted

    def track_connection(self, conn: Any) -> None:
        with self._lock:
            if self._aborted:
                should_close = True
            else:
                self._conns.add(conn)
                should_close = False
        if should_close:
            shutdown_connection(conn)
            raise TimeBoxExceeded(0.0)

    def abort(self) -> None:
        with self._lock:
            self._aborted = True
            conns = list(self._conns)
            self._conns.clear()
        for conn in conns:
            shutdown_connection(conn)

    def clear_connections(self) -> None:
        with self._lock:
            self._conns.clear()

    def left(self) -> float:
        wall = self._end - self._clock()
        if self._remaining_fn is None:
            return wall
        return min(wall, self._remaining_fn())

    def work(self) -> float:
        """The time an action gives its work, so that its writes still fit."""
        return max(0.0, self.left() - WRITE_SECONDS)


def grant(context: Any, floor: float, cap: float | None = None) -> float | None:
    """The seconds the next piece of work may run, or ``None`` when less than ``floor`` is left."""
    lambda_context = getattr(context, "lambda_context", None)
    if lambda_context is None:
        logger.warning("No Lambda context; the invocation's remaining time is not known")
        return cap if cap is not None else floor
    left = float(lambda_context.get_remaining_time_in_millis()) / 1000 - RESERVE_SECONDS
    if left < floor:
        return None
    return left if cap is None else min(left, cap)


def remaining(context: Any) -> int:
    """The invocation's remaining whole seconds, rounded up; 0 with no Lambda context."""
    lambda_context = getattr(context, "lambda_context", None)
    if lambda_context is None:
        return 0
    return int(math.ceil(float(lambda_context.get_remaining_time_in_millis()) / 1000))


def deadline_for(context: Any, seconds: float, *, step_name: str = "") -> Deadline:
    """Build a deadline bounded by both monotonic time and the Lambda invocation reserve."""
    lambda_context = getattr(context, "lambda_context", None)
    if lambda_context is None:
        return Deadline(seconds, step_name=step_name)

    def _remaining() -> float:
        return float(lambda_context.get_remaining_time_in_millis()) / 1000 - RESERVE_SECONDS

    return Deadline(seconds, remaining_fn=_remaining, step_name=step_name)


@contextlib.contextmanager
def use_deadline(deadline: Deadline | None, *, enforce_wall_clock: bool = False) -> Iterator[None]:
    """Bind ``deadline`` for SDK helpers and optionally abort live sockets on expiry."""
    if deadline is not None:
        install_urllib3_hook(_CURRENT_DEADLINE)
    timer: threading.Timer | None = None
    if enforce_wall_clock and deadline is not None:
        left = deadline.left()
        if left <= 0.0:
            deadline.abort()
        else:
            timer = threading.Timer(left, deadline.abort)
            timer.daemon = True
            timer.start()
    token = _CURRENT_DEADLINE.set(deadline)
    try:
        yield
    finally:
        if timer is not None:
            timer.cancel()
        if deadline is not None:
            deadline.clear_connections()
        _CURRENT_DEADLINE.reset(token)


def current_deadline() -> Deadline | None:
    """Return the active step deadline, if any."""
    return _CURRENT_DEADLINE.get()


def check_deadline(deadline: Deadline | None = None) -> None:
    """Raise ``TimeBoxExceeded`` if the active or supplied deadline has elapsed."""
    active = deadline if deadline is not None else _CURRENT_DEADLINE.get()
    if active is not None and active.left() <= 0.0:
        raise TimeBoxExceeded(0.0)


def boto_config(deadline: Deadline | None = None) -> Any:
    """Return a single-attempt botocore Config bounded to the remaining step deadline."""
    from botocore.config import Config as BotoConfig

    active = deadline if deadline is not None else _CURRENT_DEADLINE.get()
    if active is None:
        return BotoConfig(
            connect_timeout=_DEFAULT_CONNECT_TIMEOUT,
            read_timeout=_DEFAULT_READ_TIMEOUT,
            retries={"total_max_attempts": 1},
        )
    left = active.left()
    if left <= 0.0:
        raise TimeBoxExceeded(0.0)
    connect = min(_DEFAULT_CONNECT_TIMEOUT, left * 0.25)
    read = min(_DEFAULT_READ_TIMEOUT, left - connect)
    return BotoConfig(
        connect_timeout=connect,
        read_timeout=read,
        retries={"total_max_attempts": 1},
    )


def is_boto_timeout(exc: BaseException) -> bool:
    """Return whether ``exc`` is a botocore connect/read timeout or wrapped TimeBoxExceeded."""
    from botocore.exceptions import ConnectTimeoutError, HTTPClientError, ReadTimeoutError

    if isinstance(exc, ConnectTimeoutError | ReadTimeoutError):
        return True
    if isinstance(exc, HTTPClientError):
        inner = exc.kwargs.get("error")
        return isinstance(inner, TimeBoxExceeded)
    return False
