"""A write that fails while a paused run continues never costs the user the run."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from _question_runs_helpers import QuestionsOnlyPipeline, make_record, make_runs
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from whitespace.agents._orchestrator_question_actions import submit_answers
from whitespace.agents._orchestrator_session import AnalysisSession
from whitespace.agents._tool_loop import TerminalToolError
from whitespace.schemas.question import UserAnswer


def _answered(text: str) -> AnalysisSession:
    answer = UserAnswer(question_id="q-1", status="answered", answer=text)
    return AnalysisSession(question_answers=[answer])


@pytest.mark.parametrize(
    ("method", "nth", "finished"),
    [
        ("aput", 1, False),
        ("aput", 2, True),
        ("aput_writes", 1, True),
        ("aput_writes", 2, True),
        ("aput_writes", 3, True),
    ],
)
async def test_the_run_continues_after_a_full_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, nth: int, finished: bool
) -> None:
    """A second half that finished keeps the answers it used; any other takes the new ones."""
    runs, store, halves, _ = await make_runs(tmp_path, [make_record("q-1")])
    pipeline = QuestionsOnlyPipeline(runs, store)
    await runs.start("gap", "job-1", {"run_id": "job-1"})
    real, calls = getattr(AsyncSqliteSaver, method), []

    async def write(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) >= nth:
            raise sqlite3.OperationalError("database or disk is full")
        return await real(*args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(AsyncSqliteSaver, method, write)
        with pytest.raises(TerminalToolError, match="disk is full"):
            await submit_answers(pipeline, _answered("First answer"))  # type: ignore[arg-type]
    assert await pipeline.pending_questions() is not None

    text = await submit_answers(pipeline, _answered("Second answer"))  # type: ignore[arg-type]
    if finished:
        assert "already finished with your earlier answers" in text
        text = await submit_answers(pipeline, _answered("First answer"))  # type: ignore[arg-type]

    used = "First answer" if finished else "Second answer"
    assert "Gap analysis complete" in text
    assert halves.second_answers[-1][0]["answer"] == used
    assert [r.answer for r in await store.list_question_records()] == [used]
    assert await pipeline.pending_questions() is None


async def test_a_run_that_lost_only_its_question_continues_with_the_answer(tmp_path: Path) -> None:
    runs, store, halves, _ = await make_runs(tmp_path, [make_record("q-1")])
    pipeline = QuestionsOnlyPipeline(runs, store)
    await runs.start("gap", "job-1", {"run_id": "job-1"})
    with sqlite3.connect(tmp_path / "checkpoints.db") as db:
        db.execute("DELETE FROM writes")
    db.close()

    text = await submit_answers(pipeline, _answered("First answer"))  # type: ignore[arg-type]

    assert "Gap analysis complete" in text
    assert halves.second_answers[-1][0]["answer"] == "First answer"
