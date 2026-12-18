import asyncio
import functools
import logging
import uuid
from collections.abc import Callable, Coroutine
from typing import Any

from whitespace.domain import JobResult, JobStatus
from whitespace.queue.base import JobQueue

logger = logging.getLogger(__name__)

JobHandler = Callable[[str, dict[str, Any]], Coroutine[Any, Any, dict[str, Any]]]


class LocalAsyncQueue(JobQueue):
    """Runs jobs as asyncio background tasks. For BYOK Docker mode."""

    def __init__(self) -> None:
        self._jobs: dict[str, JobResult] = {}
        self._handlers: dict[str, JobHandler] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def register_handler(self, job_type: str, handler: JobHandler) -> None:
        self._handlers[job_type] = handler

    async def enqueue(self, job_type: str, payload: dict[str, Any]) -> str:
        job_id = uuid.uuid4().hex
        self._jobs[job_id] = JobResult(job_id=job_id, status=JobStatus.PENDING)

        handler = self._handlers.get(job_type)
        if handler is None:
            self._jobs[job_id] = JobResult(
                job_id=job_id,
                status=JobStatus.FAILED,
                error=f"No handler registered for job_type={job_type}",
            )
            return job_id

        task = asyncio.create_task(self._run_job(job_id, job_type, handler, payload))
        self._tasks[job_id] = task
        task.add_done_callback(functools.partial(self._on_done, job_id, job_type))
        logger.info("LocalAsyncQueue: enqueued job_id=%s type=%s", job_id, job_type)
        return job_id

    def _on_done(self, job_id: str, job_type: str, task: asyncio.Task[None]) -> None:
        self._tasks.pop(job_id, None)
        if not task.cancelled():
            return
        current = self._jobs.get(job_id)
        if current is None or current.status in (JobStatus.PENDING, JobStatus.RUNNING):
            logger.error("LocalAsyncQueue: job_id=%s type=%s cancelled", job_id, job_type)
            self._jobs[job_id] = JobResult(
                job_id=job_id,
                status=JobStatus.FAILED,
                error="Job was cancelled",
            )

    async def get_status(self, job_id: str) -> JobResult:
        result = self._jobs.get(job_id)
        if result is None:
            return JobResult(
                job_id=job_id,
                status=JobStatus.FAILED,
                error=f"Unknown job_id={job_id}",
            )
        return result

    async def _run_job(
        self,
        job_id: str,
        job_type: str,
        handler: JobHandler,
        payload: dict[str, Any],
    ) -> None:
        self._jobs[job_id] = JobResult(job_id=job_id, status=JobStatus.RUNNING)
        try:
            result_data = await handler(job_id, payload)
            self._jobs[job_id] = JobResult(
                job_id=job_id, status=JobStatus.COMPLETED, result=result_data
            )
            logger.info("LocalAsyncQueue: job_id=%s completed", job_id)
        except asyncio.CancelledError:
            logger.error("LocalAsyncQueue: job_id=%s type=%s cancelled", job_id, job_type)
            self._jobs[job_id] = JobResult(
                job_id=job_id,
                status=JobStatus.FAILED,
                error="Job was cancelled",
            )
            raise
        except Exception as exc:
            logger.error(
                "LocalAsyncQueue: job_id=%s type=%s failed: %s",
                job_id,
                job_type,
                exc,
            )
            self._jobs[job_id] = JobResult(job_id=job_id, status=JobStatus.FAILED, error=str(exc))
