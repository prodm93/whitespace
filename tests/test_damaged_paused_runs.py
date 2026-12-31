"""A paused run whose saved data is damaged ends clearly, and a new run can start."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from _question_runs_helpers import NEED, FakeGapHalves, QuestionsOnlyPipeline, make_record
from langgraph.errors import EmptyChannelError, EmptyInputError, InvalidUpdateError

from whitespace.agents._orchestrator_question_actions import (
    NO_QUESTIONS_WAITING,
    guard_new_run,
    submit_answers,
)
from whitespace.agents._orchestrator_session import AnalysisSession
from whitespace.agents._tool_loop import TerminalToolError
from whitespace.orchestration._council_halves import GapHalves, IdeationHalves
from whitespace.orchestration._question_pause import QuestionPauseShell
from whitespace.orchestration._question_runs import QuestionRuns
from whitespace.retrieval_errors import CheckpointIntegrityError
from whitespace.schemas.question import QuestionRecord, UserAnswer
from whitespace.store.sqlite_store import SqliteSessionStore

NEXT = "The run cannot continue. Start a new run."
_STATE = {"run_id": "job-1", "domain": "energy", "profile": None, "keep_findings": False}
_IDEA_STATE = {"run_id": "job-1", "gap_run_id": "gap-1", "selected_needs": [NEED]}


class _NeverRuns:
    """A council whose second half must not start on damaged data."""

    async def run_second_half(self, *_: Any) -> Any:
        raise AssertionError("the council started on damaged data")


class _Halves(FakeGapHalves):
    """Asks two questions, then loads the saved state as the real council does."""

    def __init__(self, stage: Any, extra: dict[str, Any], drop: str = "") -> None:
        super().__init__([make_record("q-1"), make_record("q-2")])
        self.stage, self.extra, self.drop = stage, extra, drop

    async def first(self, state: dict[str, Any]) -> dict[str, Any]:
        saved = {**await super().first(state), **self.extra}
        return {key: value for key, value in saved.items() if key != self.drop}

    async def second(self, state: dict[str, Any], answers: list[dict[str, Any]]) -> dict[str, Any]:
        council: Any = _NeverRuns()
        real = GapHalves(council) if self.stage == "gap" else IdeationHalves(council)
        return await real.second(state, answers)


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


async def _assert_free_again(pipeline: QuestionsOnlyPipeline) -> None:
    assert await pipeline.pending_questions() is None
    assert await guard_new_run(pipeline, AnalysisSession()) is None  # type: ignore[arg-type]
    records = await _records(pipeline)
    assert (records["q-1"].status, records["q-1"].answer) == ("answered", "Below 90 C")
    assert records["q-2"].status == "skipped"


def _sql(name: str, statement: str, *values: Any) -> Callable[[Path], None]:
    def run(folder: Path) -> None:
        with sqlite3.connect(folder / name) as db:
            db.execute(statement, values)
        db.close()

    return run


def _only_the_start(folder: Path) -> None:
    """Remove every step after the one that the first half starts from."""
    first = "(SELECT checkpoint_id FROM checkpoints ORDER BY checkpoint_id LIMIT 2)"
    _sql("checkpoints.db", f"DELETE FROM checkpoints WHERE checkpoint_id NOT IN {first}")(folder)
    _sql("checkpoints.db", "DELETE FROM writes")(folder)


@pytest.mark.parametrize(
    ("stage", "extra", "drop"),
    [
        ("gap", {"candidates": [{"title": "PRIVATE"}]}, ""),
        ("gap", {"candidates": 7}, ""),
        ("gap", {"run_memory": {"unknown": "PRIVATE"}}, ""),
        ("gap", {"evidence_by_role": {"gap_identifier_1": {"unknown": "PRIVATE"}}}, ""),
        ("ideation", {"initial_evidence": {"unknown": "PRIVATE"}}, ""),
        ("ideation", {"candidates": [{"title": "PRIVATE"}]}, ""),
    ],
)
async def test_a_damaged_council_state_ends_the_paused_run(
    tmp_path: Path, stage: str, extra: dict[str, Any], drop: str
) -> None:
    state = _STATE if stage == "gap" else _IDEA_STATE
    pipeline = await _paused(tmp_path, _Halves(stage, extra, drop), state)

    with pytest.raises(TerminalToolError) as stopped:
        await submit_answers(pipeline, _answers())  # type: ignore[arg-type]

    assert str(stopped.value).endswith(NEXT)
    assert "PRIVATE" not in str(stopped.value)
    await _assert_free_again(pipeline)


@pytest.mark.parametrize(
    "damage",
    [
        _sql("checkpoints.db", "UPDATE checkpoints SET checkpoint = ?", b"\xc1damaged"),
        _sql("checkpoints.db", "UPDATE writes SET value = ?", b"\xc1damaged"),
        _sql(
            "checkpoints.db",
            "UPDATE checkpoints SET checkpoint = substr(checkpoint, 1, length(checkpoint) / 2)",
        ),
        _only_the_start,
    ],
    ids=["checkpoint", "writes", "cut off", "steps lost"],
)
async def test_damaged_progress_ends_the_paused_run(
    tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    pipeline = await _paused(tmp_path, _two_questions(), {"run_id": "job-1"})
    damage(tmp_path)

    with pytest.raises(TerminalToolError) as stopped:
        await submit_answers(pipeline, _answers())  # type: ignore[arg-type]

    assert str(stopped.value).endswith(NEXT)
    await _assert_free_again(pipeline)


@pytest.mark.parametrize("error", [InvalidUpdateError, EmptyChannelError, EmptyInputError])
async def test_progress_that_langgraph_refuses_ends_the_paused_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    pipeline = await _paused(tmp_path, _two_questions(), {"run_id": "job-1"})

    async def refuse(*_: Any) -> None:
        raise error("PRIVATE")

    with monkeypatch.context() as patched:
        patched.setattr("langgraph.checkpoint.sqlite.aio.AsyncSqliteSaver.aget_tuple", refuse)
        with pytest.raises(TerminalToolError) as stopped:
            await submit_answers(pipeline, _answers())  # type: ignore[arg-type]

    assert str(stopped.value).endswith(NEXT)
    assert "PRIVATE" not in str(stopped.value)
    await _assert_free_again(pipeline)


@pytest.mark.parametrize("fresh_start", [False, True])
async def test_a_damaged_file_is_named_and_does_not_keep_the_run(
    tmp_path: Path, fresh_start: bool
) -> None:
    pipeline = await _paused(tmp_path, _two_questions(), {"run_id": "job-1"})
    path = tmp_path / "checkpoints.db"
    path.write_bytes(b"damaged" * 1000)

    with pytest.raises(Exception, match="Move it to another place") as stopped:
        if fresh_start:
            await guard_new_run(pipeline, AnalysisSession(fresh_start=True))  # type: ignore[arg-type]
        else:
            await submit_answers(pipeline, _answers())  # type: ignore[arg-type]
    assert str(path) in str(stopped.value)
    assert await pipeline.pending_questions() is None

    path.unlink()
    assert pipeline._question_runs is not None
    outcome = await pipeline._question_runs.start("gap", "job-2", {"run_id": "job-2"})
    assert len(outcome.questions) == 2


async def test_a_busy_file_does_not_end_the_paused_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = await _paused(tmp_path, _two_questions(), {"run_id": "job-1"})

    async def busy(*_: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patched:
        patched.setattr("langgraph.checkpoint.sqlite.aio.AsyncSqliteSaver.setup", busy)
        with pytest.raises(TerminalToolError, match="locked"):
            await submit_answers(pipeline, _answers())  # type: ignore[arg-type]

    assert await pipeline.pending_questions() is not None
    assert "Gap analysis complete" in await submit_answers(pipeline, _answers())  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "damage", [{"needs": [{"title": "PRIVATE"}]}, {"discards": [7]}, {"domain": None}]
)
async def test_a_damaged_finished_result_ends_the_paused_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: dict[str, Any]
) -> None:
    halves = _two_questions()
    pipeline = await _paused(tmp_path, halves, {"run_id": "job-1"})

    async def damaged(*_: Any) -> dict[str, Any]:
        return {"needs": [], "discards": [], "run_id": "job-1", "domain": "d", **damage}

    monkeypatch.setattr(halves, "second", damaged)
    with pytest.raises(TerminalToolError) as stopped:
        await submit_answers(pipeline, _answers())  # type: ignore[arg-type]

    assert str(stopped.value) == f"The saved result of this run is damaged. {NEXT}"
    await _assert_free_again(pipeline)


async def test_a_damaged_finished_run_keeps_the_answers_it_finished_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = await _paused(tmp_path, _two_questions(), {"run_id": "job-1"})

    async def full_disk(*_: Any) -> None:
        raise OSError("disk is full")

    with monkeypatch.context() as patched:
        patched.setattr(pipeline._store, "save_gap_run", full_disk)
        with pytest.raises(TerminalToolError, match="disk is full"):
            await submit_answers(pipeline, _answers())  # type: ignore[arg-type]
    _sql("checkpoints.db", "UPDATE checkpoints SET checkpoint = ?", b"\xc1damaged")(tmp_path)

    other = UserAnswer(question_id="q-1", status="answered", answer="Another answer")
    with pytest.raises(TerminalToolError, match="damaged"):
        await submit_answers(pipeline, AnalysisSession(question_answers=[other]))  # type: ignore[arg-type]

    await _assert_free_again(pipeline)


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


async def test_a_run_that_starts_on_a_damaged_file_says_which_file(tmp_path: Path) -> None:
    path = tmp_path / "checkpoints.db"
    path.write_bytes(b"damaged" * 1000)

    with pytest.raises(CheckpointIntegrityError, match="Move it to another place") as stopped:
        await _paused(tmp_path, _two_questions(), {"run_id": "job-1"})

    assert str(path) in str(stopped.value)


async def test_a_fresh_start_keeps_the_answers_of_a_run_that_failed(tmp_path: Path) -> None:
    halves = _two_questions(failures=1)
    pipeline = await _paused(tmp_path, halves, {"run_id": "job-1"})
    with pytest.raises(TerminalToolError):
        await submit_answers(pipeline, _answers())  # type: ignore[arg-type]

    assert await guard_new_run(pipeline, AnalysisSession(fresh_start=True)) is None  # type: ignore[arg-type]

    await _assert_free_again(pipeline)


def _two_questions(**options: Any) -> FakeGapHalves:
    return FakeGapHalves([make_record("q-1"), make_record("q-2")], **options)
