"""Single gap stages: a fresh start, kept findings, the group size, and the history embeddings."""

from __future__ import annotations

from pathlib import Path

from _gap_stages_helpers import World, _finding, _json

from whitespace.orchestration._gap_stages import GapStages
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.store.sqlite_store import SqliteSessionStore
from whitespace.tools._vector_cache import VectorCache


async def _world_with_history(tmp_path: Path) -> World:
    store = SqliteSessionStore(tmp_path / "s.db")
    await store.save_raw_findings("old", [_finding(i, "robotics", f"r{i}") for i in range(3)])
    return World(store, [_finding(1)])


async def test_a_fresh_start_reads_no_history_and_embeds_nothing_for_it(tmp_path: Path) -> None:
    world = await _world_with_history(tmp_path)
    stages = world.stages()

    fresh = await stages.prepare(
        ProfessionalProfile(), "energy", [], keep_findings=False, run_id="r", fresh_start=True
    )
    usual = await stages.prepare(
        ProfessionalProfile(), "energy", [], keep_findings=False, run_id="r", fresh_start=False
    )

    assert fresh["history"] == {"gap_runs": [], "discards": [], "findings": []}
    assert fresh["embed_texts"] == []
    assert len(usual["history"]["findings"]) == 3


async def test_the_last_dedup_slice_keeps_the_new_findings_only_when_asked(
    tmp_path: Path,
) -> None:
    world = World(SqliteSessionStore(tmp_path / "s.db"), [_finding(1), _finding(2)])
    stages = world.stages()

    for run_id, keep in (("kept", True), ("not-kept", False)):
        state = _json(
            await stages.prepare(
                ProfessionalProfile(),
                "energy",
                [],
                keep_findings=keep,
                run_id=run_id,
                fresh_start=True,
            )
        )
        searched = _json(await stages.search(state, None))
        assert (await stages.dedup(searched, None, None, seconds=100))["done"]

    kept = await world.store.list_raw_findings("kept")
    assert sorted(f.title for f in kept) == ["Finding new 1", "Finding new 2"]
    assert await world.store.list_raw_findings("not-kept") == []


async def test_the_last_dedup_slice_gives_the_group_size_and_one_for_no_bulk(
    tmp_path: Path,
) -> None:
    world = World(SqliteSessionStore(tmp_path / "s.db"), [_finding(1)])
    groups = []

    for size in (4, 0):
        stages = GapStages(world.council, world.store, world.dedup, group_size=size)
        state = _json(
            await stages.prepare(
                ProfessionalProfile(),
                "energy",
                [],
                keep_findings=False,
                run_id="r",
                fresh_start=True,
            )
        )
        searched = _json(await stages.search(state, None))
        groups.append((await stages.dedup(searched, None, None, seconds=100))["group"])

    assert groups == [4, 1]


async def test_with_the_history_embedded_first_the_search_embeds_nothing(tmp_path: Path) -> None:
    world = await _world_with_history(tmp_path)
    stages = world.stages()
    state = _json(
        await stages.prepare(
            ProfessionalProfile(),
            "energy",
            [],
            keep_findings=False,
            run_id="r",
            fresh_start=False,
        )
    )
    cache = VectorCache((await stages.embed(state, 0, seconds=100))["vectors"])
    before = len(world.embedder.embedded())

    await stages.search(state, cache)

    assert len(world.embedder.embedded()) == before
    assert before > 0


async def test_a_failed_embedding_ends_the_slices_with_no_vectors(tmp_path: Path) -> None:
    world = await _world_with_history(tmp_path)
    stages = world.stages()
    state = _json(
        await stages.prepare(
            ProfessionalProfile(),
            "energy",
            [],
            keep_findings=False,
            run_id="r",
            fresh_start=False,
        )
    )

    async def fail(_texts: list[str]) -> list[list[float]]:
        raise ConnectionError("embedding service down")

    world.embedder.create_batch = fail  # type: ignore[method-assign]

    assert await stages.embed(state, 0, seconds=100) == {
        "next": 0,
        "done": True,
        "vectors": {},
        "failed": True,
    }
