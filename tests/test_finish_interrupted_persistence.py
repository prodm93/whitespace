"""Interrupted finish persistence across SQLite/DynamoDB, gap/ideation, non-empty/empty."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _fake_sessions_table import install_sessions_table
from _gap_stages_helpers import World, _finding, _json

from whitespace.orchestration._ideation_stages import IdeationStages
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.idea import IdeationProposal
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.store.base import SessionStore
from whitespace.store.dynamo_store import DynamoSessionStore
from whitespace.store.sqlite_store import SqliteSessionStore

_NEED_X = UnmetNeed(title="Gap X", description="dx", current_state="c", why_unmet="w")
_NEED_Y = UnmetNeed(title="Gap Y", description="dy", current_state="c", why_unmet="w")
_IDEA_X = IdeationProposal(
    title="Idea X",
    problem_statement="p",
    technical_approach="t",
    why_this_person="y",
    differentiation_from_prior_art="d",
    limitations="l",
)
_IDEA_Y = IdeationProposal(
    title="Idea Y",
    problem_statement="p",
    technical_approach="t",
    why_this_person="y",
    differentiation_from_prior_art="d",
    limitations="l",
)


@pytest.fixture(params=["sqlite", "dynamodb"])
def store(request: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SessionStore:
    if request.param == "sqlite":
        return SqliteSessionStore(tmp_path / "s.db")
    install_sessions_table(monkeypatch)
    return DynamoSessionStore("sessions", "us-east-1", owner="user_a")


async def _identified(world: World, domain: str = "energy") -> dict[str, Any]:
    stages = world.stages()
    state = _json(
        await stages.prepare(
            ProfessionalProfile(hard_skills=["Kilns"]),
            domain,
            [],
            keep_findings=False,
            run_id="run-1",
            fresh_start=True,
        )
    )
    searched = _json(await stages.search(state, None))
    deduped = _json((await stages.dedup(searched, None, None, seconds=100))["state"])
    return _json(await stages.identify(_json(await stages.ontology(deduped)), None))


def _fail_once(monkeypatch: pytest.MonkeyPatch, obj: Any, attr: str) -> None:
    original = getattr(obj, attr)
    fired = False

    async def _wrapped(*args: Any, **kwargs: Any) -> Any:
        nonlocal fired
        if not fired:
            fired = True
            raise RuntimeError(f"injected failure in {attr}")
        return await original(*args, **kwargs)

    monkeypatch.setattr(obj, attr, _wrapped)


@pytest.mark.parametrize(
    ("first_nonempty", "fail_attr"),
    [
        (True, "save_gap_run"),
        (True, "save_discards"),
        (False, "save_discards"),
        (False, "mark_empty_run"),
    ],
)
async def test_interrupted_gap_finish_never_publishes_a_rejected_candidate(
    store: SessionStore,
    monkeypatch: pytest.MonkeyPatch,
    first_nonempty: bool,
    fail_attr: str,
) -> None:
    world = World(store, [_finding(1)])
    identified = await _identified(world)
    stages = world.stages()

    first_needs = [_NEED_Y] if first_nonempty else []
    discard_x = [{"title": "Gap X", "description": "dx", "reason": "rejected", "domain": "energy"}]
    attempt = 0

    async def _second_half(_mid: Any) -> tuple[list[UnmetNeed], list[dict[str, str]]]:
        nonlocal attempt
        attempt += 1
        if attempt == 1:
            return first_needs, discard_x
        return [_NEED_X], []

    world.council.run_second_half = _second_half  # type: ignore[method-assign]
    _fail_once(monkeypatch, store, fail_attr)

    with pytest.raises(RuntimeError, match=f"injected failure in {fail_attr}"):
        await stages.finish(identified)

    result = await stages.finish(identified)

    published_titles = {n["title"] for n in result["needs"]}
    discarded_titles = {d["title"] for d in await store.list_discards("gap")}
    assert published_titles.isdisjoint(discarded_titles)
    assert published_titles == {n.title for n in first_needs}
    assert "Gap X" in discarded_titles


@pytest.mark.parametrize(
    ("first_nonempty", "fail_attr"),
    [
        (True, "save_idea_run"),
        (True, "save_discards"),
        (False, "save_discards"),
        (False, "mark_empty_run"),
    ],
)
async def test_interrupted_ideation_finish_never_publishes_a_rejected_candidate(
    store: SessionStore,
    monkeypatch: pytest.MonkeyPatch,
    first_nonempty: bool,
    fail_attr: str,
) -> None:
    from test_ideation_halves import _NEED as IDEA_NEED
    from test_ideation_halves import _council

    council = _council()

    async def context_for(_fresh: bool) -> str:
        return "Graph context"

    stages = IdeationStages(council.graph, store, context_for)
    state: dict[str, Any] = json.loads(
        json.dumps(await stages.first([IDEA_NEED], ProfessionalProfile(), fresh_start=False))
    )

    first_props = [_IDEA_Y] if first_nonempty else []
    discard_x = [{"title": "Idea X", "description": "dx", "reason": "rejected", "domain": ""}]
    attempt = 0

    async def _second_half(_mid: Any) -> tuple[list[IdeationProposal], list[dict[str, str]]]:
        nonlocal attempt
        attempt += 1
        if attempt == 1:
            return first_props, discard_x
        return [_IDEA_X], []

    council.graph.run_second_half = _second_half  # type: ignore[method-assign]
    _fail_once(monkeypatch, store, fail_attr)

    with pytest.raises(RuntimeError, match=f"injected failure in {fail_attr}"):
        await stages.finish(state, run_id="job-1-ideation-0-0", gap_run_id="g", job_id="job-1")

    result = await stages.finish(state, run_id="job-1-ideation-0-0", gap_run_id="g", job_id="job-1")

    published_titles = {p["title"] for p in result["proposals"]}
    discarded_titles = {d["title"] for d in await store.list_discards("idea")}
    assert published_titles.isdisjoint(discarded_titles)
    assert published_titles == {p.title for p in first_props}
    assert "Idea X" in discarded_titles


async def test_gap_finish_normalises_domain_consistently_on_first_and_repeated_calls(
    store: SessionStore,
) -> None:
    world = World(store, [_finding(1)])
    identified = await _identified(world, domain="  Solar PV  ")
    stages = world.stages()

    first = await stages.finish(identified)
    world.council.run_second_half = AsyncMock(return_value=([], []))  # type: ignore[method-assign]
    again = await stages.finish(identified)

    assert first["domain"] == "solar pv"
    assert again["domain"] == "solar pv"
    assert again == first
