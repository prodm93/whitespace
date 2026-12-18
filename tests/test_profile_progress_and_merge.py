"""Profile slice work-budget handover and lossless project merging."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _durable_fakes import FakeClock, FakeDurableContext

from whitespace.agents._profile_merge import merge_profiles
from whitespace.agents.profile_agent import ProfileAgent
from whitespace.schemas.profile import ProfessionalProfile, ProjectSummary


@pytest.mark.parametrize("spent", [29.99, 31.0])
def test_saas_profile_slice_recovers_from_first_short_work_window(
    monkeypatch: pytest.MonkeyPatch, spent: float
) -> None:
    import _actions
    import _dispatch

    class _OneChunkLoader:
        async def iter_chunks(self, *_a: Any, **_kw: Any) -> Any:
            yield "batch-1"

    agent = ProfileAgent(None, None, _OneChunkLoader())  # type: ignore[arg-type]
    calls: list[str] = []

    async def _extract(text: str) -> ProfessionalProfile:
        calls.append(text)
        await asyncio.sleep(0.05)
        return ProfessionalProfile(hard_skills=["electrochemistry"])

    monkeypatch.setattr(agent, "_extract_batch", _extract)
    monkeypatch.setattr(_actions, "current_owner", lambda: "u1")
    monkeypatch.setattr(
        _actions,
        "get_pipeline",
        lambda: SimpleNamespace(extract_profile_slice=agent.extract_slice),
    )
    monkeypatch.setattr(_actions._stage_state, "slice_exists", AsyncMock(return_value=False))
    monkeypatch.setattr(_actions._stage_state, "save_slice", AsyncMock(return_value=True))
    monkeypatch.setattr(_actions, "save_artifact", AsyncMock(return_value="profile-ref"))

    clock = FakeClock()
    clock.advance(750.0)
    ctx = FakeDurableContext(clock=clock)
    first_call = [True]

    async def _localize(*_a: Any, **_kw: Any) -> list[str]:
        if first_call[0]:
            first_call[0] = False
            clock.advance(spent)
        return ["x.txt"]

    monkeypatch.setattr(_actions, "localise_paths", _localize)

    session: dict[str, Any] = {"profile_paths": ["uploads/u1/x.txt"]}
    result = _dispatch._handle_extract_profile(session, ctx, "job-c17")

    assert "1 hard skills" in result.result
    assert session["has_profile"] is True
    assert session["profile_ref"] == "profile-ref"
    assert ctx._journal["extract_profile_1"]["done"] is False
    assert ctx._journal["extract_profile_1"]["next"] == 0
    assert ctx._journal["extract_profile_1"].get("timed_out") is None
    assert len(calls) == 1 if spent == 31.0 else len(calls) >= 1


async def test_extract_slice_starts_zero_model_calls_when_work_budget_is_zero() -> None:
    class _OneChunkLoader:
        async def iter_chunks(self, *_a: Any, **_kw: Any) -> Any:
            yield "batch-1"

    agent = ProfileAgent(None, None, _OneChunkLoader())  # type: ignore[arg-type]
    calls: list[str] = []

    async def _extract(text: str) -> ProfessionalProfile:
        calls.append(text)
        return ProfessionalProfile(hard_skills=["a"])

    agent._extract_batch = _extract  # type: ignore[method-assign]
    out = await agent.extract_slice(["x.txt"], start_batch=0, seconds=0.0)
    assert out == {"done": False, "next": 0, "profile": None}
    assert calls == []


def test_saas_profile_slice_fails_on_two_consecutive_stalls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import _actions
    import _budget
    import _dispatch

    class _OneChunkLoader:
        async def iter_chunks(self, *_a: Any, **_kw: Any) -> Any:
            yield "batch-1"

    agent = ProfileAgent(None, None, _OneChunkLoader())  # type: ignore[arg-type]

    async def _extract(_text: str) -> ProfessionalProfile:
        await asyncio.sleep(0.05)
        return ProfessionalProfile(hard_skills=["a"])

    monkeypatch.setattr(agent, "_extract_batch", _extract)
    monkeypatch.setattr(_actions, "current_owner", lambda: "u1")
    monkeypatch.setattr(
        _actions,
        "get_pipeline",
        lambda: SimpleNamespace(extract_profile_slice=agent.extract_slice),
    )
    monkeypatch.setattr(_actions._stage_state, "slice_exists", AsyncMock(return_value=False))
    monkeypatch.setattr(_actions._stage_state, "save_slice", AsyncMock(return_value=True))

    clock = FakeClock()
    ctx = FakeDurableContext(clock=clock)

    async def _slow_localize(*_a: Any, **_kw: Any) -> list[str]:
        clock.advance(781.0)
        return ["x.txt"]

    monkeypatch.setattr(_actions, "localise_paths", _slow_localize)

    with pytest.raises(_budget.NoProgressError):
        _dispatch._handle_extract_profile({"profile_paths": ["uploads/u1/x.txt"]}, ctx, "j-stall")


@pytest.mark.parametrize(
    ("left", "right"),
    [("No corrosion", "Corrosion"), ("Corrosion", "No corrosion")],
)
def test_merge_profiles_retains_contradictory_evidence_and_unnamed_projects(
    left: str, right: str
) -> None:
    p1 = ProfessionalProfile(past_projects=[ProjectSummary(name="Cell", description=left)])
    p2 = ProfessionalProfile(
        past_projects=[
            ProjectSummary(name="Cell", description=right),
            ProjectSummary(name="", description="Unnamed catalyst screen"),
            ProjectSummary(name="   ", description="", technologies=[], outcomes=[]),
        ]
    )

    merged = merge_profiles(p1, p2)
    assert len(merged.past_projects) == 2
    named = merged.past_projects[0]
    assert named.name == "Cell"
    lines = [line.strip() for line in named.description.splitlines()]
    assert left in lines and right in lines

    unnamed = merged.past_projects[1]
    assert unnamed.name == ""
    assert unnamed.description == "Unnamed catalyst screen"

    # Genuine duplicate in a later batch is not duplicated.
    p3 = ProfessionalProfile(
        past_projects=[
            ProjectSummary(name="cell", description=f"  {right.lower()}  "),
            ProjectSummary(name="", description="  unnamed catalyst screen "),
        ]
    )
    again = merge_profiles(merged, p3)
    assert len(again.past_projects) == 2
    assert again.past_projects[0].description == named.description
