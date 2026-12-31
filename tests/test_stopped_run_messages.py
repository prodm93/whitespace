"""What the user reads when a run stops: what happened, and what to do next."""

from __future__ import annotations

import asyncio
import copy
import pickle
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from _question_runs_helpers import FakeGapHalves, QuestionsOnlyPipeline, make_record, make_runs
from neo4j.exceptions import AuthError

from whitespace.agents._graph_items import GraphBuildError
from whitespace.agents._orchestrator_question_actions import guard_new_run, submit_answers
from whitespace.agents._orchestrator_session import AnalysisSession
from whitespace.agents._tool_loop import TerminalToolError
from whitespace.config import Config
from whitespace.domain import IngestResult, JobStatus
from whitespace.orchestration._gap_research_phase import run_build_node
from whitespace.orchestration._saved_records import saved_records
from whitespace.queue.local_queue import LocalAsyncQueue
from whitespace.retrieval_errors import (
    CheckpointIntegrityError,
    CheckpointStorageError,
    RetrievalFatalError,
    RetrievalOwnershipError,
)
from whitespace.schemas.question import UserAnswer
from whitespace.tools.graph._strict_reads import foreign_record, read_errors


async def _paused(tmp_path: Path, **halves: Any) -> Any:
    """A pipeline with one paused run that waits for the answer to ``q-1``."""
    runs, store, _, _ = await make_runs(tmp_path, [make_record("q-1")], **halves)
    await runs.start("gap", "job-1", {"run_id": "job-1"})
    return QuestionsOnlyPipeline(runs, store)


def _skipped() -> AnalysisSession:
    return AnalysisSession(question_answers=[UserAnswer(question_id="q-1", status="skipped")])


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (
            CheckpointIntegrityError("Saved data is damaged."),
            "Saved data is damaged. The run cannot continue. Start a new run.",
        ),
        (
            CheckpointStorageError("Saved data could not be read."),
            "Saved data could not be read. Wait a few minutes, then try again.",
        ),
        (
            RetrievalOwnershipError("A record is not part of your data."),
            "A record is not part of your data. The run was stopped to keep users' data apart. "
            "Try again; if this happens again, report it as a fault.",
        ),
    ],
)
def test_a_stopped_run_says_what_to_do_next(error: RetrievalFatalError, text: str) -> None:
    assert str(error) == text
    assert str(copy.copy(error)) == text
    assert str(pickle.loads(pickle.dumps(error))) == text


def test_a_refused_login_names_the_credentials() -> None:
    with pytest.raises(RetrievalFatalError) as stopped, read_errors("search"):
        raise AuthError("secret detail")

    assert "check its credentials" in str(stopped.value)
    assert "try again later" in str(stopped.value)
    assert "secret" not in str(stopped.value)


def test_the_next_step_reaches_the_failed_job() -> None:
    async def handler(_job_id: str, _payload: dict[str, Any]) -> dict[str, Any]:
        raise TerminalToolError(str(foreign_record()))

    async def failed_job() -> tuple[JobStatus, str | None]:
        queue = LocalAsyncQueue()
        queue.register_handler("orchestrate", handler)
        job_id = await queue.enqueue("orchestrate", {})
        while (job := await queue.get_status(job_id)).status in ("pending", "running"):
            await asyncio.sleep(0)
        return job.status, job.error

    status, text = asyncio.run(failed_job())
    assert status == JobStatus.FAILED
    assert text == str(foreign_record())
    assert "Try again" in str(text)


def test_limits_that_do_not_fit_are_named_with_their_values() -> None:
    with pytest.raises(ValueError, match=r"_per_role \(5\) must not be above .*limit \(4\)"):
        Config(community_description_limit=4, community_description_limit_per_role=5)


async def test_a_paused_run_with_damaged_records_makes_room_for_a_new_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def second(*_: Any) -> dict[str, Any]:
        return {"never": saved_records({"gap_identifier_1": {"unknown_field": 1}})}

    monkeypatch.setattr(FakeGapHalves, "second", second)
    pipeline = await _paused(tmp_path)

    with pytest.raises(TerminalToolError) as stopped:
        await submit_answers(pipeline, _skipped())

    assert str(stopped.value) == (
        "The saved graph records of this run are damaged. The run cannot continue. Start a new run."
    )
    assert await pipeline.pending_questions() is None
    assert await guard_new_run(pipeline, AnalysisSession()) is None


async def test_a_paused_run_that_failed_for_another_reason_keeps_its_questions(
    tmp_path: Path,
) -> None:
    pipeline = await _paused(tmp_path, failures=1)

    with pytest.raises(TerminalToolError):
        await submit_answers(pipeline, _skipped())

    assert await pipeline.pending_questions() is not None


async def test_a_graph_build_that_adds_nothing_says_what_to_do() -> None:
    research = MagicMock()
    research.ingest = AsyncMock(
        return_value=IngestResult(documents_processed=0, documents_failed=3)
    )
    state: Any = {"run_id": "r", "doc_paths": ["a", "b", "c"], "findings": [], "ontology": object()}

    with pytest.raises(GraphBuildError) as stopped:
        await run_build_node(research, state)

    assert str(stopped.value) == (
        "None of the 3 documents and findings could be added to the knowledge graph. "
        "Try again in a few minutes; if this happens again, report it as a fault."
    )
