"""After a failed embed phase, the stages that need its vectors keep everything, every time."""

from __future__ import annotations

from pathlib import Path

from _gap_stages_helpers import World, _finding, _json

from whitespace.schemas.profile import ProfessionalProfile
from whitespace.store.sqlite_store import SqliteSessionStore
from whitespace.tools._vector_cache import VectorCache


async def _prepared(world: World, *, fresh_start: bool) -> dict:
    stages = world.stages()
    return _json(
        await stages.prepare(
            ProfessionalProfile(),
            "energy",
            [],
            keep_findings=False,
            run_id="r",
            fresh_start=fresh_start,
        )
    )


async def test_with_vectors_missing_every_dedup_run_keeps_all_and_embeds_nothing(
    tmp_path: Path,
) -> None:
    world = World(SqliteSessionStore(tmp_path / "s.db"), [_finding(i) for i in range(1, 4)])
    stages = world.stages()
    searched = _json(await stages.search(await _prepared(world, fresh_start=True), None))
    before = len(world.embedder.embedded())

    first = await stages.dedup(searched, None, VectorCache({}), seconds=100)
    replay = await stages.dedup(searched, None, VectorCache({}), seconds=100)

    assert first["progress"]["kept"] == replay["progress"]["kept"] == [0, 1, 2]
    assert len(world.embedder.embedded()) == before


async def test_with_the_history_phase_failed_the_search_embeds_nothing(tmp_path: Path) -> None:
    store = SqliteSessionStore(tmp_path / "s.db")
    await store.save_raw_findings("old", [_finding(i, "robotics", f"r{i}") for i in range(3)])
    world = World(store, [_finding(1)])
    state = await _prepared(world, fresh_start=False)
    assert state["embed_texts"]

    await world.stages().search(state, VectorCache({}), embed_misses=False)

    assert world.embedder.embedded() == []


async def test_with_misses_not_embedded_a_score_keeps_everything(tmp_path: Path) -> None:
    world = World(SqliteSessionStore(tmp_path / "s.db"), [])

    with world.dedup.cached(VectorCache({}), embed_misses=False):
        scores = await world.dedup.score_against(["candidate"], ["earlier need"])

    assert scores == [0.0]
    assert world.embedder.embedded() == []


async def test_with_the_findings_phase_failed_the_dedup_compares_nothing(tmp_path: Path) -> None:
    world = World(SqliteSessionStore(tmp_path / "s.db"), [_finding(1), _finding(2)])
    stages = world.stages()
    searched = _json(await stages.search(await _prepared(world, fresh_start=True), None))
    same = VectorCache({text: [1.0, 0.0] for text in searched["embed_texts"]})

    filtered = await stages.dedup(searched, None, same, seconds=100)
    failed = await stages.dedup(searched, None, same, seconds=100, semantic=False)

    assert filtered["progress"]["kept"] == [0]
    assert failed["progress"]["kept"] == [0, 1]


async def test_failed_history_embed_bypasses_prior_gate_even_with_full_findings_cache(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime

    from whitespace.schemas.gap import UnmetNeed
    from whitespace.store.base import GapRun

    store = SqliteSessionStore(tmp_path / "s.db")
    prior = UnmetNeed(title="Heat", description="Capture heat", current_state="c", why_unmet="w")
    await store.save_gap_run(
        GapRun(
            run_id="old-1",
            timestamp=datetime(2026, 12, 1, tzinfo=UTC),
            needs=[prior],
            domain="energy",
        )
    )
    world = World(store, [_finding(1)])
    stages = world.stages()
    prepared = await _prepared(world, fresh_start=False)
    searched = _json(await stages.search(prepared, VectorCache({}), embed_misses=False))
    deduped = _json((await stages.dedup(searched, None, None, seconds=100))["state"])
    ontology = _json(await stages.ontology(deduped))
    # Simulate findings cache holding every vector needed to compare candidate vs prior need.
    findings_cache = VectorCache(
        {"Heat: Capture": [1.0, 0.0], f"{prior.title}: {prior.description}": [1.0, 0.0]}
    )

    bypassed = await stages.identify(ontology, findings_cache, embed_misses=False)

    assert len(bypassed["candidates"]) == 1
    assert bypassed["gate_flags"] == {}
    assert await store.list_discards("gap") == []


async def test_failed_history_embed_skips_neighbour_scoring_even_with_cached_vectors(
    tmp_path: Path,
) -> None:
    store = SqliteSessionStore(tmp_path / "s.db")
    await store.save_raw_findings("old", [_finding(1, "robotics", "r1")])
    world = World(store, [_finding(2)])
    state = await _prepared(world, fresh_start=False)
    cached = VectorCache({text: [1.0, 0.0] for text in state["embed_texts"]})

    searched = await world.stages().search(state, cached, embed_misses=False)

    assert searched["run_memory"]["neighbours"] == ""
