"""Every ideation run keeps the job that made it; runs saved before have none."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import aiosqlite
import pytest
from _fake_sessions_table import install_sessions_table

from whitespace.orchestration._run_records import save_idea_result
from whitespace.schemas.idea import IdeationProposal
from whitespace.store.base import SessionStore
from whitespace.store.dynamo_store import DynamoSessionStore
from whitespace.store.sqlite_store import SqliteSessionStore

_PROPOSAL = IdeationProposal(
    title="Idea X",
    problem_statement="p",
    technical_approach="t",
    why_this_person="y",
    differentiation_from_prior_art="d",
    limitations="l",
)


@pytest.fixture(params=["dynamodb", "sqlite"])
def store(request: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SessionStore:
    if request.param == "sqlite":
        return SqliteSessionStore(tmp_path / "s.db")
    install_sessions_table(monkeypatch)
    return DynamoSessionStore("sessions", "us-east-1", owner="user_a")


async def test_an_ideation_run_is_read_back_with_its_job(store: SessionStore) -> None:
    await save_idea_result(store, "idea-1", "gap-1", ["Gap A"], [_PROPOSAL], [], job_id="job-1")

    assert [run.job_id for run in await store.list_idea_runs("gap-1")] == ["job-1"]


async def test_a_run_saved_before_jobs_were_kept_reads_back_with_no_job(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    async with aiosqlite.connect(path) as db:
        await db.executescript(
            """
            CREATE TABLE idea_runs (
                run_id TEXT PRIMARY KEY, gap_run_id TEXT NOT NULL,
                selected_need_titles_json TEXT NOT NULL, timestamp TEXT NOT NULL,
                proposals_json TEXT NOT NULL
            );
            INSERT INTO idea_runs VALUES ('old', 'gap-1', '[]', '2026-11-01T00:00:00', '[]');
            """
        )
    store = SqliteSessionStore(path)

    await save_idea_result(store, "new", "gap-1", ["Gap A"], [_PROPOSAL], [], job_id="job-2")

    jobs = {run.run_id: run.job_id for run in await store.list_idea_runs("gap-1")}
    assert jobs == {"old": "", "new": "job-2"}
