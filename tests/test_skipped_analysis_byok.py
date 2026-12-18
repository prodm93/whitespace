"""BYOK skipped or capped analyses must never surface rehydrated prior gaps as fresh output."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from _saas_helpers import _DONE, FakePipeline, FakeRouter, _need, _profile, _tc

from whitespace.api import handlers as byok_handlers
from whitespace.api.state import app_state
from whitespace.schemas.idea import IdeationProposal
from whitespace.store.base import GapRun
from whitespace.store.sqlite_store import SqliteSessionStore


def _prior_gap_run() -> GapRun:
    return GapRun(
        run_id="old-gap-run",
        timestamp=datetime.now(UTC),
        needs=[_need("Stale Gap A")],
        domain="robotics",
        profile=_profile(),
    )


async def test_byok_early_stop_does_not_return_stale_gaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SqliteSessionStore(str(tmp_path / "byok.db"))
    await store.save_gap_run(_prior_gap_run())
    monkeypatch.setattr(app_state, "get_store", lambda: store)
    monkeypatch.setattr(app_state, "get_profile_paths", lambda: [])
    monkeypatch.setattr(app_state, "get_pending_ingest", lambda: ("solar", [], False))

    pipeline = FakePipeline()
    pipeline.router = FakeRouter([_tc("get_status"), _DONE])

    result = await byok_handlers._run_orchestrator(
        "j-byok-stop",
        {"intent": "Run gap analysis on solar"},
        pipeline,  # type: ignore[arg-type]
    )

    assert result["status"] == "blocked"
    assert result["needs"] == []
    assert result["reason"]


async def test_byok_tool_limit_exhausted_does_not_return_stale_gaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SqliteSessionStore(str(tmp_path / "byok_cap.db"))
    await store.save_gap_run(_prior_gap_run())
    monkeypatch.setattr(app_state, "get_store", lambda: store)
    monkeypatch.setattr(app_state, "get_profile_paths", lambda: [])
    monkeypatch.setattr(app_state, "get_pending_ingest", lambda: ("solar", [], False))

    pipeline = FakePipeline()
    pipeline.router = FakeRouter([_tc("get_status")] * 15)

    result = await byok_handlers._run_orchestrator(
        "j-byok-cap",
        {"intent": "Run gap analysis on solar"},
        pipeline,  # type: ignore[arg-type]
    )

    assert result["status"] == "blocked"
    assert result["needs"] == []
    assert result["reason"]


async def test_byok_selection_only_ideation_still_succeeds_with_rehydrated_gaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SqliteSessionStore(str(tmp_path / "byok_ideate.db"))
    await store.save_gap_run(_prior_gap_run())
    monkeypatch.setattr(app_state, "get_store", lambda: store)
    monkeypatch.setattr(app_state, "get_profile_paths", lambda: [])
    monkeypatch.setattr(app_state, "get_pending_ingest", lambda: ("", [], False))

    pipeline = FakePipeline()
    pipeline.pending_questions = AsyncMock(return_value=None)  # type: ignore[attr-defined]
    pipeline.ideate = AsyncMock(  # type: ignore[attr-defined]
        return_value=[
            IdeationProposal(
                title="Idea 1",
                problem_statement="p",
                technical_approach="t",
                why_this_person="y",
                differentiation_from_prior_art="d",
                limitations="l",
            )
        ]
    )
    pipeline.router = FakeRouter([_tc("run_ideation", {"selected_titles": ["Stale Gap A"]}), _DONE])

    result = await byok_handlers._run_orchestrator(
        "j-byok-ideate",
        {
            "intent": "Ideate on Stale Gap A",
            "selected_titles": ["Stale Gap A"],
            "ask_questions": False,
        },
        pipeline,  # type: ignore[arg-type]
    )

    assert result["status"] == "done"
    assert len(result["proposals"]) == 1
    assert result["needs"] == []
