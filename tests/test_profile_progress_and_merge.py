"""Profile slice work-budget handover and lossless project merging."""

from __future__ import annotations

from typing import Any

import pytest

from whitespace.agents._profile_merge import merge_profiles
from whitespace.agents.profile_agent import ProfileAgent
from whitespace.schemas.profile import ProfessionalProfile, ProjectSummary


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
