"""Start, continue and discard runs that pause for the user's answers; one at a time."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from whitespace.orchestration._council_halves import CouncilHalves
from whitespace.orchestration._question_answers import (
    expire_open,
    names_its_run,
    normalise,
    progress_fits_row,
    with_answers,
    write_answers,
)
from whitespace.orchestration._question_pause import PauseOutcome, Progress, QuestionPauseShell
from whitespace.orchestration._question_types import (
    AnswersLocked,
    NoPendingPause,
    PauseAlreadyPending,
    QuestionRunBusy,
    ResumedRun,
    Stage,
)
from whitespace.orchestration._run_records import (
    CouncilResult,
    GapResult,
    read_result,
    save_gap_result,
    save_idea_result,
)
from whitespace.retrieval_errors import CheckpointIntegrityError
from whitespace.schemas.question import QuestionRecord, UserAnswer
from whitespace.store.base import PendingPause, SessionStore


class QuestionRuns:
    """The one place that starts, continues and discards a paused run.

    One lock covers every operation. A second operation while one runs is
    refused at once with ``QuestionRunBusy``; it never waits.
    """

    def __init__(
        self,
        store: SessionStore,
        shell: QuestionPauseShell,
        gap_halves: CouncilHalves,
        ideation_halves: CouncilHalves,
    ) -> None:
        self._store = store
        self._shell = shell
        self._halves = {"gap": gap_halves, "ideation": ideation_halves}
        self._lock = asyncio.Lock()

    def _claim(self) -> asyncio.Lock:
        if self._lock.locked():
            raise QuestionRunBusy("another question operation is running")
        return self._lock

    async def start(
        self,
        stage: Stage,
        job_id: str,
        initial: dict[str, Any],
        *,
        saved_job_id: str | None = None,
    ) -> PauseOutcome:
        """Run the first half; save a pending row when it asks questions, else the result.

        The result is saved with ``saved_job_id``, or with ``job_id`` when none is given."""
        saved_job = saved_job_id or job_id
        async with self._claim():
            if await self._store.get_pending_pause() is not None:
                raise PauseAlreadyPending("a run is already waiting for answers")
            outcome = await self._shell.run(job_id, self._halves[stage], initial)
            if outcome.questions:
                await self._store.save_pending_pause(
                    PendingPause(
                        pause_id=uuid.uuid4().hex,
                        job_id=job_id,
                        thread_id=job_id,
                        stage=stage,
                        questions=[QuestionRecord.model_validate(q) for q in outcome.questions],
                        created_at=datetime.now(UTC),
                        saved_job_id=saved_job,
                        gap_run_id=initial.get("gap_run_id"),
                    )
                )
            else:
                await self._save_result(read_result(stage, outcome.result or {}), saved_job)
            return outcome

    async def resume(self, submission: list[UserAnswer]) -> ResumedRun:
        """Continue the paused run with the user's submission and store its result.

        A run whose saved data cannot be used is dropped, because no answer can continue it
        and it would keep every new run from starting.
        """
        async with self._claim():
            pause = await self._store.get_pending_pause()
            if pause is None:
                raise NoPendingPause("no run is waiting for answers")
            answers = normalise(pause, submission)
            try:
                return await self._continue(pause, answers)
            except (CheckpointIntegrityError, NoPendingPause):
                await self._drop(pause)
                raise

    async def _continue(self, pause: PendingPause, answers: list[UserAnswer]) -> ResumedRun:
        progress = await self._checked_progress(pause, answers)
        complete = progress.status == "complete"
        if complete:
            await self._keep_answers(pause, progress.used, computed=True)
            if progress.used != answers:
                raise AnswersLocked("the run already finished with earlier answers")
        else:
            await write_answers(self._store, answers)
            await self._keep_answers(pause, answers, computed=False)
        sent = [a.model_dump(mode="json") for a in answers]
        outcome = await self._shell.resume(pause.thread_id, self._halves[pause.stage], sent)
        if not complete:
            await self._keep_answers(pause, answers, computed=True)
        return await self._finalise(pause, outcome.result or {})

    async def _checked_progress(self, pause: PendingPause, answers: list[UserAnswer]) -> Progress:
        """How far the run got, which must agree with its row. When the run cannot go on, save
        the user's answers first, unless it is known to have finished with earlier ones."""
        finished = pause.computed
        try:
            progress = await self._shell.progress(pause.thread_id, self._halves[pause.stage])
            if progress.status == "missing":
                raise NoPendingPause("the paused run is gone")
            complete = progress.status == "complete"
            lost = pause.computed and not complete
            finished = finished or complete
            if lost or not names_its_run(pause, progress.runs):
                raise CheckpointIntegrityError("The saved progress of this run is damaged.")
            if not progress_fits_row(pause, progress.asked, progress.used):
                raise CheckpointIntegrityError("The saved questions of this run are damaged.")
            return progress
        except (CheckpointIntegrityError, NoPendingPause):
            if not finished:
                await write_answers(self._store, answers)
            raise

    async def _keep_answers(
        self, pause: PendingPause, sent: list[UserAnswer], *, computed: bool
    ) -> None:
        await self._store.save_pending_pause(with_answers(pause, sent, computed=computed))

    async def discard_pending(self) -> bool:
        """Drop the paused run, if there is one."""
        async with self._claim():
            pause = await self._store.get_pending_pause()
            if pause is None:
                return False
            await self._drop(pause)
            return True

    async def _drop(self, pause: PendingPause) -> None:
        """Remove the run's row, expire its open questions and remove its thread."""
        await self._store.delete_pending_pause(pause.pause_id)
        await expire_open(self._store, pause)
        await self._shell.discard(pause.thread_id)

    async def _finalise(self, pause: PendingPause, result: dict[str, Any]) -> ResumedRun:
        """Store the result, build the full job response, and only then clear the pause."""
        original_job = pause.saved_job_id or pause.job_id
        saved = read_result(pause.stage, result)
        await self._save_result(saved, original_job)
        if isinstance(saved, GapResult):
            resumed = ResumedRun(
                stage=pause.stage, needs=saved.needs, proposals=[], gap_run_id=saved.run_id
            )
        else:
            runs = await self._store.list_idea_runs(job_id=original_job)
            proposals = [p for run in reversed(runs) for p in run.proposals] or saved.proposals
            resumed = ResumedRun(
                stage=pause.stage, needs=[], proposals=proposals, gap_run_id=saved.gap_run_id
            )
        await self._store.delete_pending_pause(pause.pause_id)
        return resumed

    async def _save_result(self, saved: CouncilResult, job_id: str) -> None:
        if isinstance(saved, GapResult):
            await save_gap_result(
                self._store,
                saved.run_id,
                saved.domain,
                saved.needs,
                saved.discards,
                keep_findings=saved.keep_findings,
                profile=saved.profile,
            )
        else:
            await save_idea_result(
                self._store,
                saved.run_id,
                saved.gap_run_id,
                saved.selected_need_titles,
                saved.proposals,
                saved.discards,
                job_id=job_id,
            )
