"""Equivalent request inputs have the same meaning across both orchestrators."""

from typing import Any
from unittest.mock import AsyncMock

import pytest
from _saas_helpers import FakePipeline, _need, _profile

from whitespace.agents._orchestrator_actions import OrchestratorActions
from whitespace.agents._orchestrator_session import AnalysisSession


@pytest.mark.parametrize("confirmed, requested", [([], "A"), (["A"], "B"), (["B"], "B")])
async def test_same_selection_refusal(confirmed: list[str], requested: str) -> None:
    from _actions import _ideation_choice

    p: Any = FakePipeline()
    p.pending_questions = AsyncMock(return_value=None)
    s = AnalysisSession(profile=_profile(), needs=[_need("A")], user_selected_titles=confirmed)
    args = {"selected_titles": [requested]}
    local = await OrchestratorActions(p, s).dispatch("run_ideation", args)
    durable = _ideation_choice(
        {
            "profile": _profile().model_dump(),
            "needs": [_need("A").model_dump()],
            "user_selected_titles": confirmed,
        },
        args,
    )["refused"]
    assert local == durable["summary"]
    assert s.blocked_reason is None and not durable["session_updates"]


def test_status_uses_the_same_fields_with_mode_specific_selections() -> None:
    from _loop import _compute_status

    s = AnalysisSession(
        profile=_profile(),
        domain="solar",
        keep_findings=True,
        needs=[_need("A")],
        user_selected_titles=["A"],
    )
    local = s.format_status().splitlines()
    durable = _compute_status(
        {
            "has_profile": True,
            "domain": "solar",
            "keep_findings": True,
            "need_titles": ["A"],
            "user_selected_titles": ["A"],
        }
    ).splitlines()
    assert local[:6] == durable[:6] and local[7] == durable[7]
    assert local[6] == "user-selected gaps: ['A']"
    assert durable[6] == "user-selected gaps: ['gap-1'] (use these IDs as selected_titles)"
    assert len(local) == 10 and len(durable) == 8
