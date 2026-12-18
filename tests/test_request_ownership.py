"""Request-mode ownership and answer-consumption enforcement."""

from __future__ import annotations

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


@pytest.mark.parametrize(
    ("tools", "expected_status", "expected_ideate", "expected_effects"),
    [
        (["run_gap_analysis"], "blocked", 0, ["release", "blocked"]),
        (["stage", "run_gap_analysis"], "blocked", 0, ["release", "blocked"]),
        (["extract_profile", "stage", "run_gap_analysis"], "blocked", 0, ["release", "blocked"]),
        (["run_gap_analysis", "run_ideation"], "done", 1, ["release", "done"]),
        (["run_ideation", "run_gap_analysis"], "done", 1, ["release", "done"]),
    ],
)
def test_saas_selection_only_never_runs_gap_or_converts_reservation(
    monkeypatch: pytest.MonkeyPatch,
    request: Any,
    tools: list[str],
    expected_status: str,
    expected_ideate: int,
    expected_effects: list[str],
) -> None:
    import _gap_actions
    import _gap_step
    import handler

    pipeline = FakePipeline(needs=[_need("Unexpected Fresh Gap")])
    pipeline.extract_profile_slice = AsyncMock(  # type: ignore[attr-defined]
        side_effect=AssertionError("must not extract profile")
    )
    call_map = {
        "extract_profile": _tc("extract_profile"),
        "stage": _tc("stage", {"domain": "injected"}),
        "run_gap_analysis": _tc("run_gap_analysis"),
        "run_ideation": _tc("run_ideation", {"selected_titles": ["Stale Gap A"]}),
    }
    pipeline.router = FakeRouter([_tc("get_status"), *(call_map[t] for t in tools), _DONE])
    install_runtime(monkeypatch, pipeline, FakeStore(gap_run=_prior_gap_run()), request)
    monkeypatch.setattr(handler, "_validate_and_start", lambda *_a: "required")
    monkeypatch.setattr(handler, "_validate_usage_config", lambda: None)
    monkeypatch.setattr(_gap_actions, "localise_paths", AsyncMock(return_value=[]))
    effects: list[str] = []
    monkeypatch.setattr(_gap_step, "_convert_reservation", lambda *_a: effects.append("convert"))
    monkeypatch.setattr(handler, "_release_reservation", lambda *_a: effects.append("release"))
    monkeypatch.setattr(handler, "_publish", lambda _j, res: effects.append(res["status"]))

    out = handler.handler(
        _evt("j-sel-only", "Ideate", selected_titles=["Stale Gap A"], user_id="u1"),
        FakeDurableContext(),
    )

    assert out["status"] == expected_status
    assert pipeline.analyse_calls == 0
    assert pipeline.ideate_calls == expected_ideate
    assert "convert" not in effects
    assert effects == expected_effects


async def test_byok_selection_only_refuses_gap_and_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SqliteSessionStore(str(tmp_path / "byok_sel.sqlite"))
    await store.save_gap_run(_prior_gap_run())
    monkeypatch.setattr(app_state, "get_store", lambda: store)
    monkeypatch.setattr(app_state, "get_profile", lambda: _profile())
    monkeypatch.setattr(app_state, "get_profile_paths", lambda: ["cv.pdf"])
    monkeypatch.setattr(app_state, "get_pending_ingest", lambda: ("robotics", [], False))
    monkeypatch.setattr(app_state, "is_ingest_consumed", lambda: True)

    pipeline = FakePipeline(needs=[_need("Unexpected Fresh Gap")])
    pipeline.pending_questions = AsyncMock(return_value=None)  # type: ignore[attr-defined]
    pipeline.extract_profile = AsyncMock(side_effect=AssertionError("must not extract profile"))  # type: ignore[method-assign]
    pipeline.router = FakeRouter(
        [
            _tc("get_status"),
            _tc("extract_profile"),
            _tc("stage", {"domain": "hijack"}),
            _tc("run_gap_analysis"),
            _DONE,
        ]
    )

    res = await byok_handlers._run_orchestrator(
        "j-byok-sel",
        {"intent": "Ideate", "selected_titles": ["Stale Gap A"], "ask_questions": False},
        pipeline,  # type: ignore[arg-type]
    )

    assert res["status"] == "blocked"
    assert pipeline.analyse_calls == 0
    assert res["needs"] == []


async def test_byok_submitted_answers_must_be_applied_or_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_state, "get_store", lambda: None)
    monkeypatch.setattr(app_state, "get_profile", lambda: _profile())
    monkeypatch.setattr(app_state, "get_profile_paths", lambda: [])
    monkeypatch.setattr(app_state, "get_pending_ingest", lambda: ("", [], False))

    p_skip = FakePipeline()
    p_skip.resume_questions = AsyncMock()  # type: ignore[attr-defined]
    p_skip.router = FakeRouter(
        [_tc("get_status"), _tc("query_knowledge_graph", {"question": "hi"}), _DONE]
    )
    res_skip = await byok_handlers._run_orchestrator(
        "j-ans-skip",
        {"question_answers": [{"question_id": "q1", "answer": "solar"}], "intent": "Continue"},
        p_skip,  # type: ignore[arg-type]
    )
    assert res_skip["status"] == "blocked"
    assert res_skip["reason"]
    p_skip.resume_questions.assert_not_awaited()

    p_query = FakePipeline()
    p_query.router = FakeRouter(
        [_tc("get_status"), _tc("query_knowledge_graph", {"question": "hi"}), _DONE]
    )
    res_query = await byok_handlers._run_orchestrator(
        "j-query-only",
        {"intent": "query only"},
        p_query,  # type: ignore[arg-type]
    )
    assert res_query["status"] == "done"

    p_apply = FakePipeline()
    p_apply.resume_questions = AsyncMock(  # type: ignore[attr-defined]
        return_value=ResumedRun(stage="gap", needs=[_need("Applied Gap")], proposals=[])
    )
    p_apply.router = FakeRouter([_tc("get_status"), _tc("submit_question_answers"), _DONE])
    res_apply = await byok_handlers._run_orchestrator(
        "j-ans-ok",
        {"question_answers": [{"question_id": "q1", "answer": "solar"}], "intent": "Continue"},
        p_apply,  # type: ignore[arg-type]
    )
    assert res_apply["status"] == "awaiting_selection"
    assert [n["title"] for n in res_apply["needs"]] == ["Applied Gap"]
