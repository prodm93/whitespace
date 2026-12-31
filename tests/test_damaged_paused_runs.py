"""A paused run whose saved data is damaged ends clearly, and a new run can start."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from _question_runs_helpers import FakeGapHalves, QuestionsOnlyPipeline, make_record

from whitespace.agents._orchestrator_question_actions import (
    NO_QUESTIONS_WAITING,
    guard_new_run,
    submit_answers,
)
from whitespace.agents._orchestrator_session import AnalysisSession
from whitespace.orchestration._question_pause import QuestionPauseShell
from whitespace.orchestration._question_runs import QuestionRuns
from whitespace.schemas.question import QuestionRecord, UserAnswer
from whitespace.store.sqlite_store import SqliteSessionStore


async def _paused(
    tmp_path: Path, halves: FakeGapHalves, state: dict[str, Any]
) -> QuestionsOnlyPipeline:
    store = SqliteSessionStore(tmp_path / "s.db")
    await store.save_question_records(halves.records)
    shell = QuestionPauseShell(str(tmp_path / "checkpoints.db"))
    runs = QuestionRuns(store, shell, halves, halves)  # type: ignore[arg-type]
    await runs.start(halves.stage, "job-1", state)
    return QuestionsOnlyPipeline(runs, store)


def _answers() -> AnalysisSession:
    answer = UserAnswer(question_id="q-1", status="answered", answer="Below 90 C")
    return AnalysisSession(question_answers=[answer])


async def _records(pipeline: QuestionsOnlyPipeline) -> dict[str, QuestionRecord]:
    assert pipeline._store is not None
    return {r.question_id: r for r in await pipeline._store.list_question_records()}


def _sql(name: str, statement: str, *values: Any) -> Callable[[Path], None]:
    def run(folder: Path) -> None:
        with sqlite3.connect(folder / name) as db:
            db.execute(statement, values)
        db.close()

    return run


async def test_a_damaged_row_does_not_keep_new_runs_from_starting(tmp_path: Path) -> None:
    pipeline = await _paused(tmp_path, _two_questions(), {"run_id": "job-1"})
    _sql("s.db", "UPDATE pending_pauses SET pause_json = ?", '{"pause_id": 1}')(tmp_path)

    assert await pipeline.pending_questions() is None
    assert await guard_new_run(pipeline, AnalysisSession()) is None  # type: ignore[arg-type]
    assert await submit_answers(pipeline, _answers()) == NO_QUESTIONS_WAITING  # type: ignore[arg-type]
    assert pipeline._question_runs is not None
    await pipeline._question_runs.start("gap", "job-2", {"run_id": "job-2"})
    waiting = await pipeline.pending_questions()
    assert waiting is not None and waiting.job_id == "job-2"


@pytest.mark.parametrize("question_id", ["q-1", "older"])
@pytest.mark.parametrize("fresh_start", [False, True])
async def test_a_damaged_question_does_not_keep_the_run(
    tmp_path: Path, question_id: str, fresh_start: bool
) -> None:
    pipeline = await _paused(tmp_path, _two_questions(), {"run_id": "job-1"})
    assert pipeline._store is not None
    await pipeline._store.save_question_records([make_record("older", "job-0")])
    damage = "UPDATE questions SET record_json = ? WHERE question_id = ?"
    _sql("s.db", damage, '{"question": "PRIVATE"}', question_id)(tmp_path)

    if fresh_start:
        assert await guard_new_run(pipeline, AnalysisSession(fresh_start=True)) is None  # type: ignore[arg-type]
    else:
        assert "Gap analysis complete" in await submit_answers(pipeline, _answers())  # type: ignore[arg-type]

    assert await pipeline.pending_questions() is None
    assert question_id not in await _records(pipeline)
    await pipeline._store.update_question_record(question_id, status="skipped")


def _two_questions(**options: Any) -> FakeGapHalves:
    return FakeGapHalves([make_record("q-1"), make_record("q-2")], **options)
