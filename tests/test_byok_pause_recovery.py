"""BYOK pause recovery: failed proposal restoration preserves the pause and filters by job."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pytest
from _orchestrator_question_fakes import proposal
from _question_runs_helpers import FakeGapHalves, make_record

from whitespace.orchestration._question_pause import QuestionPauseShell
from whitespace.orchestration._question_runs import QuestionRuns
from whitespace.schemas.question import UserAnswer
from whitespace.store.base import IdeaRun
from whitespace.store.sqlite_store import SqliteSessionStore


class _TwoCallIdeationHalves:
    stage: Literal["gap", "ideation"] = "ideation"

    def __init__(self, asks: bool, title: str) -> None:
        self.asks = asks
        self.title = title

    async def first(self, state: dict[str, Any]) -> dict[str, Any]:
        record = make_record("q-1").model_copy(update={"stage": "ideation"})
        pending = [record.model_dump(mode="json")] if self.asks else []
        return {**state, "pending_questions": pending}

    async def second(self, state: dict[str, Any], answers: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "run_id": state["run_id"],
            "gap_run_id": "gap-1",
            "selected_need_titles": ["Gap A"],
            "proposals": [proposal(self.title).model_dump(mode="json")],
            "discards": [],
        }


class _FailOnceReadStore(SqliteSessionStore):
    def __init__(self, db_path: Path) -> None:
        super().__init__(db_path)
        self.fail_next_list = False
        self.list_calls: list[dict[str, Any]] = []

    async def list_idea_runs(
        self, gap_run_id: str | None = None, *, job_id: str | None = None
    ) -> list[IdeaRun]:
        self.list_calls.append({"gap_run_id": gap_run_id, "job_id": job_id})
        if self.fail_next_list:
            self.fail_next_list = False
            raise RuntimeError("read failed")
        return await super().list_idea_runs(gap_run_id, job_id=job_id)


async def test_failed_proposal_restoration_preserves_pause_and_allows_retry(
    tmp_path: Path,
) -> None:
    store = _FailOnceReadStore(tmp_path / "s.db")
    await store.save_question_records([make_record("q-1").model_copy(update={"stage": "ideation"})])
    shell = QuestionPauseShell(str(tmp_path / "checkpoints.db"))

    runs_a = QuestionRuns(store, shell, FakeGapHalves([]), _TwoCallIdeationHalves(False, "A"))  # type: ignore[arg-type]
    await runs_a.start(
        "ideation",
        "job-1-ideation-1",
        {"run_id": "job-1-ideation-1", "gap_run_id": "gap-1"},
        saved_job_id="job-1",
    )

    runs_b = QuestionRuns(store, shell, FakeGapHalves([]), _TwoCallIdeationHalves(True, "B"))  # type: ignore[arg-type]
    await runs_b.start(
        "ideation",
        "job-1-ideation-2",
        {"run_id": "job-1-ideation-2", "gap_run_id": "gap-1"},
        saved_job_id="job-1",
    )

    store.fail_next_list = True
    submission = [UserAnswer(question_id="q-1", status="answered", answer="Pouch cells")]
    with pytest.raises(RuntimeError, match="read failed"):
        await runs_b.resume(submission)

    assert await store.get_pending_pause() is not None
    resumed = await runs_b.resume(submission)
    assert [p.title for p in resumed.proposals] == ["A", "B"]
    assert await store.get_pending_pause() is None
    assert store.list_calls[-1]["job_id"] == "job-1"


async def test_sqlite_list_idea_runs_filters_by_job_id(tmp_path: Path) -> None:
    store = SqliteSessionStore(tmp_path / "s.db")
    await store.save_idea_run(
        IdeaRun(
            run_id="r-1",
            gap_run_id="g-1",
            selected_need_titles=["Gap A"],
            timestamp=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
            proposals=[proposal("A")],
            job_id="job-1",
        )
    )
    await store.save_idea_run(
        IdeaRun(
            run_id="r-2",
            gap_run_id="g-1",
            selected_need_titles=["Gap A"],
            timestamp=datetime(2026, 12, 1, 10, 1, tzinfo=UTC),
            proposals=[proposal("Other")],
            job_id="job-2",
        )
    )

    runs = await store.list_idea_runs(job_id="job-1")
    assert [r.run_id for r in runs] == ["r-1"]
