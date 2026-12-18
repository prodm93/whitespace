"""A repeated gap or ideation finish recovers its prior outcome without re-running synthesis."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _fake_sessions_table import install_sessions_table
from _gap_stages_helpers import World, _finding, _json

from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.store.base import GapRun, SessionStore
from whitespace.store.dynamo_store import DynamoSessionStore
from whitespace.store.sqlite_store import SqliteSessionStore

_NEED = UnmetNeed(title="Gap A", description="d", current_state="c", why_unmet="w")


@pytest.fixture(params=["sqlite", "dynamodb"])
def store(request: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SessionStore:
    if request.param == "sqlite":
        return SqliteSessionStore(tmp_path / "s.db")
    install_sessions_table(monkeypatch)
    return DynamoSessionStore("sessions", "us-east-1", owner="user_a")


async def _identified_state(world: World) -> dict[str, Any]:
    stages = world.stages()
    state = _json(
        await stages.prepare(
            ProfessionalProfile(hard_skills=["Kilns"]),
            "energy",
            [],
            keep_findings=True,
            run_id="run-1",
            fresh_start=True,
        )
    )
    searched = _json(await stages.search(state, None))
    done = _json((await stages.dedup(searched, None, None, seconds=100))["state"])
    return _json(await stages.identify(_json(await stages.ontology(done)), None))


async def test_repeated_gap_finish_after_non_empty_save_returns_saved_needs(
    store: SessionStore,
) -> None:
    world = World(store, [_finding(1)])
    identified = await _identified_state(world)
    stages = world.stages()

    first = await stages.finish(identified)
    empty = AsyncMock(return_value=([], []))
    world.council.run_second_half = empty  # type: ignore[method-assign]

    identified["keep_findings"] = False
    again = await stages.finish(identified)

    assert first["needs"]
    assert again == first
    assert empty.await_count == 0
    (saved,) = await store.list_gap_runs()
    assert saved.keep_findings is True
    assert [n.title for n in saved.needs] == [n["title"] for n in first["needs"]]


async def test_repeated_gap_finish_after_empty_result_does_not_resynthesise(
    store: SessionStore,
) -> None:
    world = World(store, [_finding(1)])
    identified = await _identified_state(world)
    stages = world.stages()
    world.council.run_second_half = AsyncMock(return_value=([], []))  # type: ignore[method-assign]

    first = await stages.finish(identified)
    non_empty = AsyncMock(return_value=([_NEED], []))
    world.council.run_second_half = non_empty  # type: ignore[method-assign]

    again = await stages.finish(identified)

    assert first["needs"] == []
    assert again == first
    assert non_empty.await_count == 0
    assert await store.list_gap_runs() == []


async def test_repeated_ideation_finish_after_empty_result_does_not_resynthesise(
    store: SessionStore,
) -> None:
    from test_ideation_halves import _NEED as IDEA_NEED
    from test_ideation_halves import _council

    from whitespace.orchestration._ideation_stages import IdeationStages

    council = _council()

    async def context_for(fresh_start: bool) -> str:
        return "Graph context"

    stages = IdeationStages(council.graph, store, context_for)
    state: dict[str, Any] = json.loads(
        json.dumps(await stages.first([IDEA_NEED], ProfessionalProfile(), fresh_start=False))
    )
    council.graph.run_second_half = AsyncMock(return_value=([], []))  # type: ignore[method-assign]

    from whitespace.schemas.idea import IdeationProposal

    idea = IdeationProposal(
        title="Idea X",
        problem_statement="p",
        technical_approach="t",
        why_this_person="y",
        differentiation_from_prior_art="d",
        limitations="l",
    )
    first = await stages.finish(state, run_id="job-1-ideation-0-0", gap_run_id="g", job_id="job-1")
    non_empty = AsyncMock(return_value=([idea], []))
    council.graph.run_second_half = non_empty  # type: ignore[method-assign]

    again = await stages.finish(state, run_id="job-1-ideation-0-0", gap_run_id="g", job_id="job-1")

    assert first["proposals"] == []
    assert again == first
    assert non_empty.await_count == 0
    assert await store.list_idea_runs() == []


async def test_dynamo_get_gap_run_reads_index_consistently_without_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = install_sessions_table(monkeypatch)
    table.page_size = 1
    store_a = DynamoSessionStore("sessions", "us-east-1", owner="user_a")
    store_b = DynamoSessionStore("sessions", "us-east-1", owner="user_b")
    for day in (1, 2, 3):
        run = GapRun(
            run_id=f"gap-{day}",
            timestamp=datetime(2026, 7, day, tzinfo=UTC),
            needs=[_NEED],
            domain="energy",
        )
        await store_a.save_gap_run(run)

    found = await store_a.get_gap_run("gap-2")
    missing = await store_a.get_gap_run("missing")
    other_tenant = await store_b.get_gap_run("gap-2")

    assert found is not None and found.run_id == "gap-2"
    assert missing is None
    assert other_tenant is None
    assert table.query_calls == 0
    assert table.get_reads == [True, True, True, True]
