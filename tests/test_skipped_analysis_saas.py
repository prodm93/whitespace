"""SaaS skipped or capped analyses must never surface rehydrated prior gaps as fresh output."""

from __future__ import annotations

import sys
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
    _handler_boto3,
    _need,
    _profile,
    _tc,
    install_runtime,
)

from whitespace.store.base import GapRun


def _prior_gap_run() -> GapRun:
    return GapRun(
        run_id="old-gap-run",
        timestamp=datetime.now(UTC),
        needs=[_need("Stale Gap A")],
        domain="robotics",
        profile=_profile(),
    )


def test_saas_early_stop_after_extract_does_not_return_stale_gaps(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _actions
    import _gap_actions
    import handler

    pipeline = FakePipeline()
    pipeline.router = FakeRouter([_tc("get_status"), _tc("extract_profile"), _DONE])
    install_runtime(monkeypatch, pipeline, FakeStore(gap_run=_prior_gap_run()), request)
    local = AsyncMock(side_effect=lambda paths, _owner, **_kw: paths)
    monkeypatch.setattr(_actions, "localise_paths", local)
    monkeypatch.setattr(_gap_actions, "localise_paths", local)
    monkeypatch.setitem(sys.modules, "boto3", _handler_boto3())
    monkeypatch.setattr(handler, "_validate_and_start", lambda _jid, _uid: "not_required")

    result = handler.handler(
        _evt(
            "j-new",
            "Run gap analysis on solar",
            domain="solar",
            profile_paths=["uploads/u1/cv.pdf"],
            user_id="u1",
        ),
        FakeDurableContext(),
    )

    assert result["status"] == "blocked"
    assert result["needs"] == []
    assert result["reason"]


def test_saas_tool_limit_exhausted_does_not_return_stale_gaps(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import handler

    pipeline = FakePipeline()
    pipeline.router = FakeRouter([_tc("get_status")] * 15)
    install_runtime(monkeypatch, pipeline, FakeStore(gap_run=_prior_gap_run()), request)
    monkeypatch.setitem(sys.modules, "boto3", _handler_boto3())
    monkeypatch.setattr(handler, "_validate_and_start", lambda _jid, _uid: "not_required")

    result = handler.handler(
        _evt("j-cap", "Run gap analysis on solar", domain="solar", user_id="u1"),
        FakeDurableContext(),
    )

    assert result["status"] == "blocked"
    assert result["needs"] == []
    assert result["reason"]


def test_saas_query_with_prior_gaps_completes_without_returning_stale_gaps(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import handler

    pipeline = FakePipeline()
    pipeline.router = FakeRouter(
        [_tc("get_status"), _tc("query_knowledge_graph", {"question": "status?"}), _DONE]
    )
    install_runtime(monkeypatch, pipeline, FakeStore(gap_run=_prior_gap_run()), request)
    monkeypatch.setitem(sys.modules, "boto3", _handler_boto3())
    monkeypatch.setattr(handler, "_validate_and_start", lambda _jid, _uid: "not_required")

    result = handler.handler(
        _evt("j-q", "What is in the graph?", user_id="u1"),
        FakeDurableContext(),
    )

    assert result["status"] == "done"
    assert result["needs"] == []


def test_saas_fresh_user_staged_early_stop_is_blocked(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _actions
    import _gap_actions
    import handler

    pipeline = FakePipeline()
    pipeline.router = FakeRouter([_tc("get_status"), _tc("extract_profile"), _DONE])
    install_runtime(monkeypatch, pipeline, FakeStore(gap_run=None), request)
    local = AsyncMock(side_effect=lambda paths, _owner, **_kw: paths)
    monkeypatch.setattr(_actions, "localise_paths", local)
    monkeypatch.setattr(_gap_actions, "localise_paths", local)
    monkeypatch.setitem(sys.modules, "boto3", _handler_boto3())
    monkeypatch.setattr(handler, "_validate_and_start", lambda _jid, _uid: "not_required")

    result = handler.handler(
        _evt(
            "j-fresh-stop",
            "Run gap analysis on solar",
            domain="solar",
            profile_paths=["uploads/u1/cv.pdf"],
            user_id="u1",
        ),
        FakeDurableContext(),
    )

    assert result["status"] == "blocked"
    assert result["needs"] == []
    assert result["reason"]


def test_zero_need_gap_run_followed_by_tool_cap_is_done_not_blocked() -> None:
    import _loop

    result = _loop._compute_final_result(
        {
            "proposals": [],
            "needs": [],
            "needs_rehydrated": False,
            "blocked_reason": None,
            "gap_analysis_ran": True,
            "query_answered": False,
            "ideation_ran": False,
            "limit_reached": True,
            "domain": "solar",
        }
    )

    assert result["status"] == "done"
    assert result["needs"] == []
    assert result["reason"] is None
