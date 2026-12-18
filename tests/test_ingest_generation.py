"""Concurrent BYOK restaging generation isolation."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _saas_helpers import _DONE, FakePipeline, FakeRouter, _need, _profile, _tc

from whitespace.api import handlers as byok_handlers
from whitespace.api.state import app_state
from whitespace.orchestration._question_types import PausedForQuestions, ResumedRun
from whitespace.schemas.question import QuestionRecord


@pytest.mark.parametrize(
    "overlap_mode", ["restage_domain", "replace_profile", "failed_a", "paused_a"]
)
async def test_byok_concurrent_restage_survives_completion_of_earlier_run(
    monkeypatch: pytest.MonkeyPatch, overlap_mode: str
) -> None:
    monkeypatch.setattr(app_state, "get_store", lambda: None)
    monkeypatch.setattr(app_state, "get_profile", lambda: _profile())
    app_state.set_profile_paths([])
    app_state.set_pending_ingest("old", ["old.txt"], False)

    p1 = FakePipeline()
    p1.pending_questions = AsyncMock(return_value=None)  # type: ignore[attr-defined]

    async def during_gap(*_a: Any, **_kw: Any) -> Any:
        if overlap_mode == "restage_domain":
            app_state.set_pending_ingest("new", ["new.txt"], False)
            return [_need("old")]
        if overlap_mode == "replace_profile":
            app_state.set_profile_paths(["new_cv.pdf"])
            return [_need("old")]
        if overlap_mode == "failed_a":
            raise RuntimeError("boom")
        return PausedForQuestions(
            stage="gap",
            questions=[
                QuestionRecord(
                    question_id="q1",
                    run_id="j-a",
                    stage="gap",
                    purpose="clarify",
                    asker_role="gap_identifier",
                    question="Q?",
                    hypothesis="H",
                    rationale="R",
                    asked=True,
                    created_at=datetime.now(UTC),
                )
            ],
        )

    if overlap_mode == "paused_a":
        p1.analyse_gaps_with_questions = during_gap  # type: ignore[attr-defined]
    else:
        p1.analyse_gaps = during_gap  # type: ignore[attr-defined]
    p1.router = FakeRouter([_tc("get_status"), _tc("run_gap_analysis"), _DONE])

    if overlap_mode == "failed_a":
        with pytest.raises(RuntimeError, match="boom"):
            await byok_handlers._run_orchestrator(
                "j-a",
                {"intent": "analyse", "ask_questions": False},
                p1,  # type: ignore[arg-type]
            )
    else:
        await byok_handlers._run_orchestrator(
            "j-a",
            {"intent": "analyse", "ask_questions": overlap_mode == "paused_a"},
            p1,  # type: ignore[arg-type]
        )

    assert app_state.is_ingest_consumed() is False
    p2 = FakePipeline()
    p2.router = FakeRouter(
        [_tc("get_status"), _tc("query_knowledge_graph", {"question": "q"}), _DONE]
    )
    res2 = await byok_handlers._run_orchestrator(
        "j-b",
        {"intent": "analyse new"},
        p2,  # type: ignore[arg-type]
    )
    assert res2["status"] == "blocked"


@pytest.mark.parametrize("stage_b_while_paused", [True, False])
async def test_resuming_paused_gap_run_only_consumes_its_own_ingest_generation(
    monkeypatch: pytest.MonkeyPatch, stage_b_while_paused: bool
) -> None:
    monkeypatch.setattr(app_state, "get_store", lambda: None)
    monkeypatch.setattr(app_state, "get_profile", lambda: _profile())
    app_state.set_profile_paths([])
    app_state.set_pending_ingest("domain_A", ["a.txt"], False)

    p1 = FakePipeline()
    p1.pending_questions = AsyncMock(return_value=None)  # type: ignore[attr-defined]
    p1.analyse_gaps_with_questions = AsyncMock(  # type: ignore[attr-defined]
        return_value=PausedForQuestions(
            stage="gap",
            questions=[
                QuestionRecord(
                    question_id="q1",
                    run_id="j-pause",
                    stage="gap",
                    purpose="clarify",
                    asker_role="gap_identifier",
                    question="Q?",
                    hypothesis="H",
                    rationale="R",
                    asked=True,
                    created_at=datetime.now(UTC),
                )
            ],
        )
    )
    p1.router = FakeRouter([_tc("get_status"), _tc("run_gap_analysis"), _DONE])
    r1 = await byok_handlers._run_orchestrator(
        "j-pause",
        {"intent": "analyse A", "ask_questions": True},
        p1,  # type: ignore[arg-type]
    )
    assert r1["status"] == "awaiting_answers"
    assert app_state.is_ingest_consumed() is False

    if stage_b_while_paused:
        app_state.set_pending_ingest("domain_B", ["b.txt"], False)

    p2 = FakePipeline()
    p2.resume_questions = AsyncMock(  # type: ignore[attr-defined]
        return_value=ResumedRun(stage="gap", needs=[_need("Gap A")], proposals=[])
    )
    p2.router = FakeRouter([_tc("get_status"), _tc("submit_question_answers"), _DONE])
    r2 = await byok_handlers._run_orchestrator(
        "j-resume",
        {"intent": "continue", "question_answers": [{"question_id": "q1", "answer": "yes"}]},
        p2,  # type: ignore[arg-type]
    )
    assert r2["status"] == "awaiting_selection"
    assert app_state.is_ingest_consumed() is (not stage_b_while_paused)

    p3 = FakePipeline()
    p3.router = FakeRouter(
        [_tc("get_status"), _tc("query_knowledge_graph", {"question": "q"}), _DONE]
    )
    r3 = await byok_handlers._run_orchestrator(
        "j-after",
        {"intent": "query"},
        p3,  # type: ignore[arg-type]
    )
    assert r3["status"] == ("blocked" if stage_b_while_paused else "done")


async def test_concurrent_stage_tool_does_not_overwrite_newer_ingest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_state, "get_store", lambda: None)
    monkeypatch.setattr(app_state, "get_profile", lambda: _profile())
    app_state.set_profile_paths([])
    app_state.set_pending_ingest("domain_A", ["a.txt"], False)

    p = FakePipeline()
    p.pending_questions = AsyncMock(return_value=None)  # type: ignore[attr-defined]
    p.analyse_gaps = AsyncMock(return_value=[_need("Gap A")])  # type: ignore[attr-defined]

    class _RaceRouter(FakeRouter):
        async def call(self, **kwargs: Any) -> dict[str, Any]:
            if self._i == 0:
                app_state.set_pending_ingest("domain_B", ["b.txt"], True)
            return await super().call(**kwargs)

    p.router = _RaceRouter(
        [
            _tc("stage", {"domain": "stale_A", "keep_findings": False}),
            _tc("run_gap_analysis"),
            _DONE,
        ]
    )
    await byok_handlers._run_orchestrator(
        "j-race-stage",
        {"intent": "analyse A", "ask_questions": False},
        p,  # type: ignore[arg-type]
    )

    assert app_state.get_pending_ingest() == ("domain_B", ["b.txt"], True)
    assert app_state.is_ingest_consumed() is False
