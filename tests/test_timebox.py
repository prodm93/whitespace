"""A time box runs one awaitable for at most its seconds plus a short grace for the cancel."""

from __future__ import annotations

import asyncio
import logging
import time

import pytest

from whitespace.timebox import TimeBoxExceeded, within


async def test_work_that_ends_in_time_gives_its_result() -> None:
    async def quick() -> str:
        await asyncio.sleep(0)
        return "done"

    assert await within(quick(), 1.0) == "done"


async def test_work_that_raises_gives_its_error() -> None:
    async def broken() -> None:
        raise ValueError("bad input")

    with pytest.raises(ValueError, match="bad input"):
        await within(broken(), 1.0)


async def test_slow_work_that_ends_when_cancelled_raises_after_about_its_seconds() -> None:
    started = time.monotonic()

    with pytest.raises(TimeBoxExceeded):
        await within(asyncio.sleep(10), 0.05)

    assert time.monotonic() - started < 0.5


async def test_work_that_ignores_the_cancel_is_left_behind_after_the_grace(
    caplog: pytest.LogCaptureFixture,
) -> None:
    release = asyncio.Event()

    async def stubborn() -> None:
        while not release.is_set():
            try:
                await asyncio.sleep(0.01)
            except asyncio.CancelledError:
                continue

    started = time.monotonic()
    try:
        with caplog.at_level(logging.WARNING), pytest.raises(TimeBoxExceeded):
            await within(stubborn(), 0.05, grace=0.1)

        assert time.monotonic() - started < 0.5
        assert "Work did not end 0.1 seconds after it was cancelled" in caplog.text
    finally:
        release.set()
        await asyncio.sleep(0.05)


async def test_work_that_finishes_with_a_result_during_the_grace_gives_it() -> None:
    async def finishes_on_cancel() -> str:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            return "saved"
        return "not reached"

    assert await within(finishes_on_cancel(), 0.05, grace=0.5) == "saved"


async def test_a_cancelled_caller_cancels_the_work_and_the_cancel_comes_out() -> None:
    work_cancelled = asyncio.Event()

    async def work() -> None:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            work_cancelled.set()
            raise

    caller = asyncio.ensure_future(within(work(), 10.0))
    await asyncio.sleep(0.02)
    caller.cancel()

    with pytest.raises(asyncio.CancelledError):
        await caller
    await asyncio.sleep(0)
    assert work_cancelled.is_set()


def test_the_time_box_error_is_not_a_timeout_error() -> None:
    assert not issubclass(TimeBoxExceeded, TimeoutError)
