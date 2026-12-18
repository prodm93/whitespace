"""Complete failure of all parallel council members raises instead of succeeding empty."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from whitespace.orchestration._council_common import AllCouncilMembersFailedError, collect_batches
from whitespace.orchestration._gap_research_phase import (
    run_craft_queries_node,
    run_identifiers_node,
)
from whitespace.orchestration._ideation_generation_phase import (
    run_ideators_node,
    run_novelty_node,
)
from whitespace.orchestration._research_stage import RunMemory
from whitespace.schemas.gap import CandidateGap
from whitespace.schemas.idea import CandidateIdea
from whitespace.schemas.profile import ProfessionalProfile


def _gap_state() -> dict[str, Any]:
    return {
        "profile": ProfessionalProfile(hard_skills=["Python"], domain_knowledge=["energy"]),
        "domain": "energy",
        "doc_paths": [],
        "keep_findings": False,
        "run_id": "run-1",
        "run_memory": RunMemory(),
        "findings_text": "(no research findings)",
    }


def _idea_state(candidates: list[CandidateIdea] | None = None) -> dict[str, Any]:
    return {
        "selected_needs": [],
        "graph_context": "ctx",
        "profile": ProfessionalProfile(),
        "candidates": candidates or [],
    }


def _fake_identifier(
    *,
    queries_err: Exception | None = None,
    run_err: Exception | None = None,
    gaps: list[CandidateGap] | None = None,
) -> Any:
    ident = MagicMock()
    if queries_err is not None:
        ident.craft_queries = AsyncMock(side_effect=queries_err)
    else:
        ident.craft_queries = AsyncMock(return_value=["q1"])
    if run_err is not None:
        ident.run = AsyncMock(side_effect=run_err)
    else:
        ident.run = AsyncMock(
            return_value=SimpleNamespace(gaps=gaps or [], findings="notes", proposed_questions=[])
        )
    return ident


def _fake_ideator(
    *,
    run_err: Exception | None = None,
    novelty_err: Exception | None = None,
    ideas: list[CandidateIdea] | None = None,
) -> Any:
    ideator = MagicMock()
    if run_err is not None:
        ideator.run = AsyncMock(side_effect=run_err)
    else:
        ideator.run = AsyncMock(
            return_value=SimpleNamespace(ideas=ideas or [], proposed_questions=[])
        )
    if novelty_err is not None:
        ideator.novelty_filter = AsyncMock(side_effect=novelty_err)
    else:
        ideator.novelty_filter = AsyncMock(return_value=(ideas or [], []))
    return ideator


def _fake_research() -> Any:
    research = MagicMock()
    research.gate_pool = AsyncMock(side_effect=lambda pool, *_a, **_kw: (pool, {}))
    return research


async def test_all_identifiers_failing_raises() -> None:
    identifiers = {
        f"gap_identifier_{i}": _fake_identifier(run_err=RuntimeError(f"boom {i}")) for i in range(3)
    }

    with pytest.raises(AllCouncilMembersFailedError):
        await run_identifiers_node(identifiers, _fake_research(), _gap_state())  # type: ignore[arg-type]


async def test_partial_identifier_success_is_preserved_even_when_empty() -> None:
    identifiers = {
        "gap_identifier_0": _fake_identifier(run_err=RuntimeError("boom 0")),
        "gap_identifier_1": _fake_identifier(run_err=RuntimeError("boom 1")),
        "gap_identifier_2": _fake_identifier(gaps=[]),
    }

    out = await run_identifiers_node(identifiers, _fake_research(), _gap_state())  # type: ignore[arg-type]

    assert out["candidates"] == []


async def test_all_identifiers_succeeding_with_zero_gaps_succeeds() -> None:
    identifiers = {f"gap_identifier_{i}": _fake_identifier(gaps=[]) for i in range(3)}

    out = await run_identifiers_node(identifiers, _fake_research(), _gap_state())  # type: ignore[arg-type]

    assert out["candidates"] == []


async def test_all_identifiers_failing_craft_queries_raises() -> None:
    identifiers = {
        f"gap_identifier_{i}": _fake_identifier(queries_err=RuntimeError(f"q {i}"))
        for i in range(3)
    }

    with pytest.raises(AllCouncilMembersFailedError):
        await run_craft_queries_node(identifiers, _gap_state())  # type: ignore[arg-type]


async def test_all_ideators_failing_raises() -> None:
    ideators = {f"ideator_{i}": _fake_ideator(run_err=RuntimeError(f"boom {i}")) for i in range(3)}

    with pytest.raises(AllCouncilMembersFailedError):
        await run_ideators_node(ideators, _idea_state())  # type: ignore[arg-type]


async def test_all_ideators_failing_novelty_check_raises() -> None:
    cand = CandidateIdea(
        title="Idea A",
        description="d",
        technical_sketch="s",
        candidate_id="ideator_0-1",
        source_role="ideator_0",
        source_model="m",
    )
    ideators = {"ideator_0": _fake_ideator(novelty_err=RuntimeError("novelty down"))}

    with pytest.raises(AllCouncilMembersFailedError):
        await run_novelty_node(ideators, MagicMock(), _idea_state([cand]))  # type: ignore[arg-type]


async def test_collect_batches_preserves_cancelled_error() -> None:
    import asyncio

    async def _cancelled() -> str:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await collect_batches(["r1"], [_cancelled()], "test")
