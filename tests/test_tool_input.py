"""Reject malformed model input before it can select an unintended gap."""

from datetime import UTC, datetime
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

from whitespace.agents._orchestrator_actions import OrchestratorActions
from whitespace.agents._orchestrator_session import AnalysisSession
from whitespace.store.base import GapRun

_INVALID = [None, [{"id": "gap-1"}], {"A": False}, "ABC", ["A", 23]]


@pytest.mark.parametrize("raw", _INVALID)
async def test_local_selection_shape(raw: Any) -> None:
    p: Any = FakePipeline()
    p.pending_questions = AsyncMock(return_value=None)
    p.ideate = AsyncMock(return_value=[])
    session = AnalysisSession(
        profile=_profile(), needs=[_need("A")], user_selected_titles=["A"], ask_questions=False
    )
    await OrchestratorActions(p, session).dispatch("run_ideation", {"selected_titles": raw})
    p.ideate.assert_not_awaited()


@pytest.mark.parametrize("raw", [*_INVALID, {"gap-1": False}, "oversized"])
def test_invalid_decision(raw: Any, monkeypatch: pytest.MonkeyPatch, request: Any) -> None:
    import handler

    prior = GapRun(run_id="r", timestamp=datetime.now(UTC), profile=_profile(), needs=[_need("A")])
    p = FakePipeline()
    oversized = raw == "oversized"
    turn = (
        _tc("stage", {"domain": "課" * 5400})
        if oversized
        else _tc("run_ideation", {"selected_titles": raw})
    )
    p.router = FakeRouter([_tc("get_status"), turn, _DONE])
    install_runtime(monkeypatch, p, FakeStore(gap_run=prior), request)
    monkeypatch.setattr(handler, "_validate_and_start", lambda *_: "not_required")
    monkeypatch.setattr(handler, "_publish", lambda *_: None)
    event = _evt(
        "job",
        "Research" if oversized else "Ideate",
        user_id="u",
        selected_titles=[] if oversized else ["A"],
    )
    result = handler.handler(event, FakeDurableContext())
    assert not p.ideate_calls and not p.gap_stages.domains
    assert result["status"] == "blocked"
    if oversized:
        assert "size" in result["reason"]
