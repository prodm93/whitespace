"""Gap finish runs inside the vector cache and enforces the 200-miss cache limit."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

from _durable_fakes import FakeDurableContext
from _gap_stages_helpers import World, _finding, _json
from _saas_helpers import FakePipeline, FakeStore, _profile, install_runtime

from whitespace.schemas.gap import CandidateGap, GapExploration
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.store.sqlite_store import SqliteSessionStore
from whitespace.tools._vector_cache import VectorCache


async def _identified_with_refs(tmp_path: Path, ref_count: int) -> tuple[World, dict[str, Any]]:
    store = SqliteSessionStore(tmp_path / "s.db")
    world = World(store, [_finding(1)])
    cand = CandidateGap(
        title="Heat",
        description="Capture",
        evidence=[f"graph: ref-{i}" for i in range(ref_count)],
        source_model="m",
    )
    world.identifier.run = AsyncMock(
        return_value=GapExploration(
            gaps=[cand],
            findings="### query_graph({'q': 'heat'})\nfound heat data\n\nSummary text",
        )
    )
    stages = world.stages()
    prepared = _json(
        await stages.prepare(
            ProfessionalProfile(),
            "energy",
            [],
            keep_findings=False,
            run_id="run-1",
            fresh_start=True,
        )
    )
    searched = _json(await stages.search(prepared, None))
    deduped = _json((await stages.dedup(searched, None, None, seconds=100))["state"])
    identified = _json(await stages.identify(_json(await stages.ontology(deduped)), None))
    world.embedder.batches.clear()
    return world, identified


async def test_gap_finish_with_201_uncached_texts_enforces_cache_miss_limit(
    tmp_path: Path,
) -> None:
    world, identified = await _identified_with_refs(tmp_path, ref_count=199)

    out = await world.stages().finish(identified)

    assert out["needs"]
    assert world.embedder.batches == []


async def test_gap_finish_reuses_saved_cache_without_re_embedding(tmp_path: Path) -> None:
    world, identified = await _identified_with_refs(tmp_path, ref_count=2)
    cache = VectorCache(
        {
            "### query_graph({'q': 'heat'})\nfound heat data": [1.0, 0.0],
            "Heat: Capture": [1.0, 0.0],
            "ref-0": [0.0, 1.0],
            "ref-1": [0.5, 0.5],
        }
    )

    out = await world.stages().finish(identified, cache)

    assert out["needs"]
    assert world.embedder.batches == []


def test_saas_gap_finish_receives_the_saved_vector_cache(monkeypatch: Any, request: Any) -> None:
    import _gap_actions
    import _gap_step
    import _runtime

    fake = FakePipeline()
    install_runtime(monkeypatch, fake, FakeStore(), request)
    monkeypatch.setattr(
        _gap_actions, "localise_paths", AsyncMock(side_effect=lambda p, _o, **_kw: p)
    )
    monkeypatch.setattr(_gap_step, "_convert_reservation", lambda *_a: None)
    _runtime.run(_runtime.open_run("u1"))
    session = {
        "profile": _profile().model_dump(),
        "domain": "energy",
        "profile_paths": ["uploads/u1/cv.pdf"],
        "doc_paths": ["uploads/u1/doc.pdf"],
    }

    _gap_step._handle_gap_analysis(FakeDurableContext(), session, "job-1", "u1", False, "required")

    finish_calls = [arg for name, arg in fake.gap_stages.calls if name == "finish"]
    assert finish_calls == [3]
