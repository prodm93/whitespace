"""Run one awaitable for at most a given time, then cancel it and stop waiting soon after."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Awaitable, Callable
from typing import TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


class TimeBoxExceeded(Exception):
    """The work did not end within its time box.

    It is not a ``TimeoutError``, so retries that repeat on ``TimeoutError`` do not repeat
    work that ran out of time.
    """


async def within(awaitable: Awaitable[T], seconds: float, *, grace: float = 15.0) -> T:
    """Return the result of ``awaitable``, or raise ``TimeBoxExceeded`` past ``seconds``.

    At the limit the work is cancelled and given ``grace`` seconds to end. Work that gives
    a result in that time returns it; work that still runs is left behind with a warning.
    The call returns after at most ``seconds + grace``. ``asyncio.wait`` is used rather
    than ``asyncio.wait_for``, which waits for a cancelled task to end. When the caller is
    cancelled, the work is cancelled and the cancellation is raised.
    """
    task = asyncio.ensure_future(awaitable)
    try:
        await asyncio.wait({task}, timeout=seconds)
        if task.done():
            return task.result()
        task.cancel()
        await asyncio.wait({task}, timeout=grace)
    except asyncio.CancelledError:
        task.cancel()
        raise
    if not task.done():
        logger.warning("Work did not end %s seconds after it was cancelled", grace)
        raise TimeBoxExceeded(f"Work passed its time box of {seconds} seconds")
    if not task.cancelled() and task.exception() is None:
        return task.result()
    raise TimeBoxExceeded(f"Work passed its time box of {seconds} seconds")


async def on_time(awaitable: Awaitable[T], ends: float, *, grace: float) -> T:
    """Return a result that is there before ``ends``, on the scale of ``time.monotonic``.

    Unlike ``within``, it refuses a result that comes while the work is being stopped.
    """
    result = await within(awaitable, max(0.0, ends - time.monotonic()), grace=grace)
    if time.monotonic() >= ends:
        raise TimeBoxExceeded("The result came after its time")
    return result


def call_within_sync(
    fn: Callable[[], T],
    remaining: Callable[[], float],
    *,
    is_aborted: Callable[[], bool] | None = None,
    on_timeout: Callable[[], None] | None = None,
    poll_seconds: float = 0.05,
) -> T:
    """Run a blocking call on a daemon helper and raise ``TimeBoxExceeded`` once time runs out."""

    def _check() -> float:
        left = float(remaining())
        if (is_aborted is not None and is_aborted()) or left <= 0.0:
            if on_timeout is not None:
                on_timeout()
            raise TimeBoxExceeded(0.0)
        return left

    _check()
    done = threading.Event()
    box: list[T] = []
    err: list[BaseException] = []

    def _worker() -> None:
        try:
            box.append(fn())
        except BaseException as exc:  # noqa: BLE001
            err.append(exc)
        finally:
            done.set()

    threading.Thread(target=_worker, daemon=True).start()
    while not done.is_set():
        done.wait(timeout=min(_check(), poll_seconds))
    _check()
    if err:
        raise err[0]
    return box[0]
