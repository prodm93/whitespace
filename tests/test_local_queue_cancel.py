"""Terminal queue state recording on cancellation in LocalAsyncQueue."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from whitespace.domain import JobStatus
from whitespace.orchestration._council_common import collect_batches
from whitespace.queue.local_queue import LocalAsyncQueue


async def test_cancelled_council_member_marks_local_queue_job_failed() -> None:
    queue = LocalAsyncQueue()

    async def cancelled_member() -> list[str]:
        raise asyncio.CancelledError()

    async def handler(_job_id: str, _payload: dict[str, Any]) -> dict[str, Any]:
        await collect_batches(["member"], [cancelled_member()], "test", require_any=True)
        return {}

    queue.register_handler("council", handler)
    job_id = await queue.enqueue("council", {})
    await asyncio.sleep(0.05)

    result = await queue.get_status(job_id)
    assert result.status == JobStatus.FAILED
    assert result.error is not None and "cancel" in result.error.lower()


async def test_parent_task_cancellation_marks_local_queue_job_failed() -> None:
    queue = LocalAsyncQueue()
    started = asyncio.Event()

    async def slow_handler(_job_id: str, _payload: dict[str, Any]) -> dict[str, Any]:
        started.set()
        await asyncio.sleep(10)
        return {}

    queue.register_handler("slow", slow_handler)
    job_id = await queue.enqueue("slow", {})
    await started.wait()

    task = queue._tasks[job_id]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    result = await queue.get_status(job_id)
    assert result.status == JobStatus.FAILED
    assert result.error is not None and "cancel" in result.error.lower()


async def test_ordinary_failure_still_marks_local_queue_job_failed() -> None:
    queue = LocalAsyncQueue()

    async def broken_handler(_job_id: str, _payload: dict[str, Any]) -> dict[str, Any]:
        raise ValueError("bad input")

    queue.register_handler("broken", broken_handler)
    job_id = await queue.enqueue("broken", {})
    await asyncio.sleep(0.05)

    result = await queue.get_status(job_id)
    assert result.status == JobStatus.FAILED
    assert result.error == "bad input"


async def test_collect_batches_still_propagates_cancellation() -> None:
    async def cancelled_member() -> str:
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await collect_batches(["m"], [cancelled_member()], "council", require_any=True)
