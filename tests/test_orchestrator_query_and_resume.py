"""Query-only stops on explicit analysis requests and same-turn post-resume gap guards."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _saas_helpers import (
    _DONE,
    FakeDurableContext,
    FakePipeline,
    FakeRouter,
    FakeStore,
    _evt,
    _handler_boto3,
    _need,
    _profile,
    _tc,
    install_runtime,
)

from whitespace.api import handlers as byok_handlers
from whitespace.api.state import app_state
from whitespace.orchestration._question_types import ResumedRun
from whitespace.store.base import GapRun
from whitespace.store.sqlite_store import SqliteSessionStore


def _prior_gap_run() -> GapRun:
    return GapRun(
        run_id="old-gap",
        timestamp=datetime.now(UTC),
        needs=[_need("Stale Gap A")],
        domain="robotics",
        profile=_profile(),
    )


def test_saas_explicit_gap_request_with_query_only_blocks(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import handler

    pipeline = FakePipeline()
    pipeline.router = FakeRouter(
        [_tc("get_status"), _tc("query_knowledge_graph", {"question": "prior art?"}), _DONE]
    )
    install_runtime(monkeypatch, pipeline, FakeStore(gap_run=_prior_gap_run()), request)
    monkeypatch.setitem(sys.modules, "boto3", _handler_boto3())
    monkeypatch.setattr(handler, "_validate_and_start", lambda _jid, _uid: "not_required")

    result = handler.handler(
        _evt("j-q-gap", "Analyse solar", domain="solar", user_id="u1"),
        FakeDurableContext(),
    )

    assert result["status"] == "blocked"
    assert result["needs"] == []
    assert result["reason"]


async def test_byok_explicit_gap_request_with_query_only_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SqliteSessionStore(str(tmp_path / "byok_q.sqlite"))
    await store.save_gap_run(_prior_gap_run())
    monkeypatch.setattr(app_state, "get_store", lambda: store)
    monkeypatch.setattr(app_state, "get_profile_paths", lambda: [])
    monkeypatch.setattr(app_state, "get_pending_ingest", lambda: ("solar", [], False))

    pipeline = FakePipeline()
    pipeline.router = FakeRouter(
        [_tc("get_status"), _tc("query_knowledge_graph", {"question": "prior art?"}), _DONE]
    )

    result = await byok_handlers._run_orchestrator(
        "j-byok-q-gap",
        {"intent": "Analyse solar"},
        pipeline,  # type: ignore[arg-type]
    )

    assert result["status"] == "blocked"
    assert result["needs"] == []
    assert result["reason"]


def test_saas_selection_request_with_query_only_blocks(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import handler

    pipeline = FakePipeline()
    pipeline.router = FakeRouter(
        [_tc("get_status"), _tc("query_knowledge_graph", {"question": "details?"}), _DONE]
    )
    install_runtime(monkeypatch, pipeline, FakeStore(gap_run=_prior_gap_run()), request)
    monkeypatch.setitem(sys.modules, "boto3", _handler_boto3())
    monkeypatch.setattr(handler, "_validate_and_start", lambda _jid, _uid: "not_required")

    result = handler.handler(
        _evt("j-q-sel", "Ideate", selected_titles=["Stale Gap A"], user_id="u1"),
        FakeDurableContext(),
    )

    assert result["status"] == "blocked"
    assert result["proposals"] == []
    assert result["reason"]


async def test_byok_same_turn_run_gap_after_submit_answers_does_not_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SqliteSessionStore(str(tmp_path / "byok_resume.sqlite"))
    monkeypatch.setattr(app_state, "get_store", lambda: store)
    monkeypatch.setattr(app_state, "get_profile_paths", lambda: [])
    monkeypatch.setattr(app_state, "get_pending_ingest", lambda: ("solar", [], False))
    monkeypatch.setattr(app_state, "get_profile", lambda: _profile())

    resumed_need = _need("Resumed Solar Gap")
    pipeline = FakePipeline()
    pipeline.pending_questions = AsyncMock(return_value=None)  # type: ignore[attr-defined]
    pipeline.resume_questions = AsyncMock(  # type: ignore[attr-defined]
        return_value=ResumedRun(stage="gap", needs=[resumed_need], proposals=[])
    )
    pipeline.analyse_gaps_with_questions = AsyncMock(  # type: ignore[attr-defined]
        side_effect=AssertionError("must not start a second gap run after resume")
    )
    pipeline.router = FakeRouter(
        [
            {
                "content": "",
                "tool_calls": [
                    {"id": "c1", "name": "get_status", "arguments": {}},
                    {"id": "c2", "name": "submit_question_answers", "arguments": {}},
                    {"id": "c3", "name": "run_gap_analysis", "arguments": {}},
                ],
                "stop_reason": "tool_use",
            },
            _DONE,
        ]
    )

    result = await byok_handlers._run_orchestrator(
        "j-resume-same-turn",
        {
            "intent": "Continue analysis with my answers",
            "question_answers": [{"question_id": "q1", "answer": "Focus on solid state"}],
        },
        pipeline,  # type: ignore[arg-type]
    )

    assert result["status"] == "awaiting_selection"
    assert [n["title"] for n in result["needs"]] == ["Resumed Solar Gap"]
    assert result["questions"] == []
    pipeline.resume_questions.assert_awaited_once()
    pipeline.analyse_gaps_with_questions.assert_not_awaited()


async def test_byok_followup_query_and_empty_ideation_after_completed_gap_are_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SqliteSessionStore(str(tmp_path / "byok_multi.sqlite"))
    monkeypatch.setattr(app_state, "get_store", lambda: store)
    monkeypatch.setattr(app_state, "get_profile", lambda: _profile())
    monkeypatch.setattr(app_state, "_domain", "")
    monkeypatch.setattr(app_state, "_doc_paths", [])
    monkeypatch.setattr(app_state, "_profile_paths", [])
    monkeypatch.setattr(app_state, "_ingest_generation", 0)
    monkeypatch.setattr(app_state, "_consumed_generation", 0)
    app_state.set_pending_ingest("solar", [], False)

    # Request 1: gap analysis finishes and consumes pending ingest.
    p1 = FakePipeline()
    p1.pending_questions = AsyncMock(return_value=None)  # type: ignore[attr-defined]
    p1.analyse_gaps = AsyncMock(return_value=[_need("Solar Gap 1")])  # type: ignore[attr-defined]
    p1.router = FakeRouter([_tc("get_status"), _tc("run_gap_analysis"), _DONE])
    r1 = await byok_handlers._run_orchestrator(
        "j-r1",
        {"intent": "Analyse solar", "ask_questions": False},
        p1,  # type: ignore[arg-type]
    )
    assert r1["status"] == "awaiting_selection"
    await store.save_gap_run(_prior_gap_run())

    # Request 2a: pure query after completed gap run must succeed, not block on stale domain.
    p2 = FakePipeline()
    p2.router = FakeRouter(
        [_tc("get_status"), _tc("query_knowledge_graph", {"question": "What is stored?"}), _DONE]
    )
    r2 = await byok_handlers._run_orchestrator("j-r2", {"intent": "What is stored?"}, p2)  # type: ignore[arg-type]
    assert r2["status"] == "done"

    # Request 2b: ideation returning 0 proposals must return done, not blocked.
    p3 = FakePipeline()
    p3.pending_questions = AsyncMock(return_value=None)  # type: ignore[attr-defined]
    p3.ideate = AsyncMock(return_value=[])  # type: ignore[attr-defined]
    p3.router = FakeRouter([_tc("run_ideation", {"selected_titles": ["Stale Gap A"]}), _DONE])
    r3 = await byok_handlers._run_orchestrator(
        "j-r3",
        {"intent": "Ideate", "selected_titles": ["Stale Gap A"], "ask_questions": False},
        p3,  # type: ignore[arg-type]
    )
    assert r3["status"] == "done"
