"""A restart with a stored profile cannot adopt another upload's documents."""

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _question_runs_helpers import make_record
from _saas_helpers import _DONE, FakePipeline, FakeRouter, _need, _profile, _tc

from whitespace.api.handlers import _run_orchestrator, register_handlers
from whitespace.api.state import app_state
from whitespace.orchestration._question_types import PausedForQuestions, ResumedRun
from whitespace.orchestration._run_records import save_gap_result
from whitespace.queue.local_queue import LocalAsyncQueue
from whitespace.store.sqlite_store import SqliteSessionStore


@pytest.mark.parametrize("paused", [True, False])
@pytest.mark.parametrize("stage", [True, False])
@pytest.mark.parametrize("same", [True, False])
async def test_documents_across_restarts(
    tmp_path: Path, paused: bool, stage: bool, same: bool
) -> None:
    store = SqliteSessionStore(tmp_path / "runs")
    app_state.set_store(store)
    profile = _profile()
    needs = [_need("Heat")]
    await save_gap_result(store, "original", "solar", needs, profile=profile)
    queue = LocalAsyncQueue()
    register_handlers(queue)
    domain = "solar" if same else "other"
    await queue._handlers["ingest"](
        "upload", {"profile_paths": ["cv.pdf"], "domain_keywords": [domain]}
    )
    pipeline: Any = FakePipeline()
    pipeline.pending_questions = AsyncMock(return_value=None)
    pipeline.router = FakeRouter([_tc("extract_profile"), _tc("run_gap_analysis"), _DONE])
    pipeline.analyse_gaps = AsyncMock(return_value=needs if same else [])
    initial_id = "original" if same else "empty"
    await _run_orchestrator(
        initial_id, {"ingest_job_id": "upload", "ask_questions": False}, pipeline
    )
    expected = ["cv.pdf"] if same else []

    first: Any = FakePipeline()
    first.pending_questions = AsyncMock(return_value=None)
    steps = [_tc("stage", {"domain": "solar"})] if stage else []
    first.router = FakeRouter([*steps, _tc("run_gap_analysis"), _DONE])
    first.analyse_gaps = AsyncMock(return_value=needs)
    first.analyse_gaps_with_questions = AsyncMock(
        return_value=PausedForQuestions("gap", [make_record("q")])
    )
    result = await _run_orchestrator(
        "one", {"fresh_start": True, "gap_run_id": "original", "ask_questions": paused}, first
    )
    call = first.analyse_gaps_with_questions if paused else first.analyse_gaps
    assert call.await_args.args == (profile, "solar", expected)
    await save_gap_result(store, "one", "solar", needs, profile=profile)
    if paused:
        assert result["status"] == "awaiting_answers"
        first.router = FakeRouter([_tc("submit_question_answers"), _DONE])
        first.resume_questions = AsyncMock(return_value=ResumedRun("gap", needs, gap_run_id="one"))
        result = await _run_orchestrator(
            "resume", {"question_answers": [{"question_id": "q", "answer": "yes"}]}, first
        )
    assert result["gap_run_id"] == "one"
    second: Any = FakePipeline()
    second.pending_questions = AsyncMock(return_value=None)
    second.analyse_gaps = AsyncMock(return_value=needs)
    second.router = FakeRouter([_tc("run_gap_analysis"), _DONE])
    await _run_orchestrator(
        "two", {"fresh_start": True, "gap_run_id": "one", "ask_questions": False}, second
    )
    assert second.analyse_gaps.await_args.args == (profile, "solar", expected)
    assert app_state.get_pending_ingest()[:2] == (domain, ["cv.pdf"])
