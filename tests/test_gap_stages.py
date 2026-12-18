"""The gap analysis run stage by stage, through JSON, gives what the council gives in one go."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from _embedder_fakes import CountingEmbedder, FakeGraphiti, StepClock
from _gap_stages_helpers import World, _finding, _json, _run_stages

from whitespace.orchestration._gap_stages import GapStages
from whitespace.orchestration._memory import load_gap_memory
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.schemas.research import RawFinding
from whitespace.store.sqlite_store import SqliteSessionStore
from whitespace.tools._vector_cache import VectorCache
from whitespace.tools.dedup import SemanticDeduplicator


async def test_the_stages_give_the_needs_of_the_council_run(tmp_path: Path) -> None:
    whole = World(SqliteSessionStore(tmp_path / "a.db"), [_finding(1), _finding(2)])
    memory = await load_gap_memory(whole.store, "energy", whole.dedup)
    needs, _ = await whole.council.run(
        ProfessionalProfile(), "energy", ["cv.pdf"], run_id="run-1", run_memory=memory
    )
    staged = World(SqliteSessionStore(tmp_path / "b.db"), [_finding(1), _finding(2)])

    out = await _run_stages(staged, ["cv.pdf"])

    assert [UnmetNeed.model_validate(n) for n in out["needs"]] == needs
    assert (out["run_id"], out["domain"]) == ("run-1", "energy")
    whole_built = whole.ingest.build.call_args.args[1]
    staged_built = staged.ingest.build.call_args.args[1]
    assert staged_built == whole_built
    assert staged.critic.run.call_args.args[0] == whole.critic.run.call_args.args[0]


async def test_finish_saves_the_run_with_its_profile_once_when_called_twice(
    tmp_path: Path,
) -> None:
    world = World(SqliteSessionStore(tmp_path / "s.db"), [_finding(1)])
    profile = ProfessionalProfile(hard_skills=["Kilns"])
    stages = world.stages()
    state = _json(
        await stages.prepare(
            profile, "energy", [], keep_findings=False, run_id="run-1", fresh_start=True
        )
    )
    searched = _json(await stages.search(state, None))
    done = _json((await stages.dedup(searched, None, None, seconds=100))["state"])
    identified = _json(await stages.identify(_json(await stages.ontology(done)), None))

    await stages.finish(identified)
    await stages.finish(identified)

    (run,) = await world.store.list_gap_runs()
    assert run.profile == profile


@pytest.mark.protects("large-history-same-result-in-slices")
async def test_a_large_history_is_embedded_and_filtered_across_invocations_once(
    tmp_path: Path,
) -> None:
    store = SqliteSessionStore(tmp_path / "s.db")
    await store.save_raw_findings("old-1", [_finding(i, "energy", f"q{i}") for i in range(300)])
    await store.save_raw_findings("old-2", [_finding(i, "robotics", f"r{i}") for i in range(200)])
    new = [_finding(i) for i in range(20)]
    world = World(store, new)
    saved: dict[str, list[float]] = {}
    calls: list[int] = []

    def fresh() -> tuple[GapStages, VectorCache]:
        return world.stages(clock=StepClock()), VectorCache(dict(saved))

    async def counted(call: Any) -> Any:
        before = len(world.embedder.embedded())
        result = await call
        calls.append(len(world.embedder.embedded()) - before)
        return result

    stages, _ = fresh()
    state = _json(
        await stages.prepare(
            ProfessionalProfile(), "energy", [], keep_findings=False, run_id="r", fresh_start=False
        )
    )
    for source in ("prepared", "searched"):
        if source == "searched":
            stages, cache = fresh()
            state = _json(await counted(stages.search(state, cache)))
        cursor, done, steps = 0, False, 0
        while not done:
            assert steps < 100, "embed loop exceeded bound"
            stages, _ = fresh()
            part = await counted(stages.embed(state, cursor, seconds=2.5))
            saved.update(part["vectors"])
            assert part["done"] or part["next"] > cursor
            cursor, done = part["next"], part["done"]
            steps += 1
    progress: dict[str, Any] | None = None
    dedup_steps = 0
    while True:
        assert dedup_steps < 100, "dedup loop exceeded bound"
        stages, cache = fresh()
        result = _json(await counted(stages.dedup(state, progress, cache, seconds=30.5)))
        if result["done"]:
            break
        prev = progress["next"] if progress else 0
        assert result["progress"]["next"] > prev
        progress = result["progress"]
        dedup_steps += 1

    memory = await load_gap_memory(
        store, "energy", SemanticDeduplicator(FakeGraphiti(CountingEmbedder()))
    )  # type: ignore[arg-type]
    one_go = World(store, new)
    expected = await one_go.research.research(
        ["q-new"],
        domain="energy",
        keep_findings=False,
        run_id="r",
        prior_queries=memory.prior_queries,
        prior_findings=memory.prior_findings,
    )
    pool = [RawFinding.model_validate(f) for f in result["state"]["findings"]]
    assert pool == expected
    embedded = world.embedder.embedded()
    assert len(embedded) == len(set(embedded))
    assert max(calls) <= 200
    assert len(calls) > 6


async def test_the_two_ideation_stages_give_the_proposals_of_the_council_run(
    tmp_path: Path,
) -> None:
    from test_ideation_halves import _NEED, _council

    from whitespace.orchestration._ideation_stages import IdeationStages

    whole, staged = _council(), _council()
    expected, _ = await whole.graph.run([_NEED], "Graph context", ProfessionalProfile())
    store = SqliteSessionStore(tmp_path / "s.db")

    async def context_for(fresh_start: bool) -> str:
        return "Graph context"

    stages = IdeationStages(staged.graph, store, context_for)
    first = _json(await stages.first([_NEED], ProfessionalProfile(), fresh_start=False))
    out = await stages.finish(
        first, run_id="job-1-ideation-0-0", gap_run_id="gap-7", job_id="job-1"
    )
    await stages.finish(first, run_id="job-1-ideation-0-0", gap_run_id="gap-7", job_id="job-1")

    assert [p["title"] for p in out["proposals"]] == [p.title for p in expected]
    (run,) = await store.list_idea_runs()
    assert (run.run_id, run.gap_run_id, run.job_id) == ("job-1-ideation-0-0", "gap-7", "job-1")
