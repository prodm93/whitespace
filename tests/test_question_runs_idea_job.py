"""An ideation run that goes through the question runs is saved with the job that started it."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from _question_runs_helpers import FakeGapHalves, make_record

from whitespace.orchestration._question_pause import QuestionPauseShell
from whitespace.orchestration._question_runs import QuestionRuns
from whitespace.schemas.idea import IdeationProposal
from whitespace.schemas.question import UserAnswer
from whitespace.store.sqlite_store import SqliteSessionStore

_PROPOSAL = IdeationProposal(
    title="Idea X",
    problem_statement="p",
    technical_approach="t",
    why_this_person="y",
    differentiation_from_prior_art="d",
    limitations="l",
)


class _IdeaHalves:
    stage: Literal["gap", "ideation"] = "ideation"

    def __init__(self, asks: bool) -> None:
        self.asks = asks

    async def first(self, state: dict[str, Any]) -> dict[str, Any]:
        record = make_record("q-1").model_copy(update={"stage": "ideation"})
        pending = [record.model_dump(mode="json")] if self.asks else []
        return {**state, "pending_questions": pending}

    async def second(self, state: dict[str, Any], answers: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "run_id": state["run_id"],
            "gap_run_id": "gap-1",
            "selected_need_titles": ["Gap A"],
            "proposals": [_PROPOSAL.model_dump(mode="json")],
            "discards": [],
        }


async def _runs(tmp_path: Path, asks: bool) -> tuple[QuestionRuns, SqliteSessionStore]:
    store = SqliteSessionStore(tmp_path / "s.db")
    if asks:
        await store.save_question_records(
            [make_record("q-1").model_copy(update={"stage": "ideation"})]
        )
    shell = QuestionPauseShell(str(tmp_path / "checkpoints.db"))
    runs = QuestionRuns(store, shell, FakeGapHalves([]), _IdeaHalves(asks))  # type: ignore[arg-type]
    return runs, store


async def test_a_run_with_no_questions_is_saved_with_its_job(tmp_path: Path) -> None:
    runs, store = await _runs(tmp_path, asks=False)

    await runs.start("ideation", "job-1", {"run_id": "job-1"})

    assert [run.job_id for run in await store.list_idea_runs()] == ["job-1"]


async def test_a_resumed_run_is_saved_with_the_job_that_started_it(tmp_path: Path) -> None:
    runs, store = await _runs(tmp_path, asks=True)
    await runs.start("ideation", "job-1", {"run_id": "job-1"})

    await runs.resume([UserAnswer(question_id="q-1", status="answered", answer="Pouch cells")])

    assert [run.job_id for run in await store.list_idea_runs()] == ["job-1"]


async def test_a_run_with_its_own_id_is_saved_with_the_supplied_job(tmp_path: Path) -> None:
    runs, store = await _runs(tmp_path, asks=False)

    await runs.start("ideation", "r-1", {"run_id": "r-1"}, saved_job_id="job-1")

    assert [(run.run_id, run.job_id) for run in await store.list_idea_runs()] == [("r-1", "job-1")]


async def test_a_resumed_run_with_its_own_id_is_saved_with_the_supplied_job(
    tmp_path: Path,
) -> None:
    runs, store = await _runs(tmp_path, asks=True)
    await runs.start("ideation", "r-1", {"run_id": "r-1"}, saved_job_id="job-1")

    await runs.resume([UserAnswer(question_id="q-1", status="answered", answer="Pouch cells")])

    assert [(run.run_id, run.job_id) for run in await store.list_idea_runs()] == [("r-1", "job-1")]
