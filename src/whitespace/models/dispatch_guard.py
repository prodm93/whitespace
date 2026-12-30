"""Refuses an optional model call that would start too late to be of use."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from whitespace.retrieval_errors import ExplorationDispatchStopped

# Provisional: an answer that starts with less time than this rarely arrives.
_LEAST_SECONDS = 5.0


class DispatchGuard:
    """One absolute time limit and one cancellation, checked before each model call.

    ``cutoff`` is on the scale of ``clock``. The check runs in the event loop and in the
    worker thread of a blocking client, so a call that waited in a queue is refused too.
    """

    def __init__(self, cutoff: float, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._cutoff = cutoff
        self._clock = clock
        self._cancelled = threading.Event()

    def until(self, cutoff: float) -> DispatchGuard:
        """A guard with the earlier of the two limits and the same cancellation."""
        guard = DispatchGuard(min(self._cutoff, cutoff), clock=self._clock)
        guard._cancelled = self._cancelled
        return guard

    def after(self, seconds: float) -> DispatchGuard:
        """A guard that ends ``seconds`` from now, or at this limit when that is earlier."""
        return self.until(self._clock() + seconds)

    def cancel(self) -> None:
        self._cancelled.set()

    def remaining(self) -> float:
        """The seconds left, zero once the limit has passed or the work was cancelled."""
        return 0.0 if self._cancelled.is_set() else max(0.0, self._cutoff - self._clock())

    def check(self) -> None:
        """Raise ``ExplorationDispatchStopped`` when a model call must not start any more."""
        if self.remaining() < _LEAST_SECONDS:
            raise ExplorationDispatchStopped("Too little time is left to start a model call")
