"""SaaS identify-to-finish vector cache preservation and profile-to-build propagation."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _durable_fakes import FakeDurableContext
from _gap_stages_helpers import World, _finding
from _saas_helpers import FakePipeline, FakeStore, _profile, install_runtime
from _saas_stage_fakes import FakeBucket, install_bucket

from whitespace.schemas.gap import CandidateGap, GapExploration, UnmetNeed
from whitespace.store.base import GapRun
from whitespace.store.sqlite_store import SqliteSessionStore


def _real_gap_world(
    tmp_path: Path, ref_count: int, monkeypatch: pytest.MonkeyPatch, request: Any
) -> tuple[World, FakeBucket]:
    import _gap_actions
    import _runtime

    store = SqliteSessionStore(tmp_path / "s.db")
    asyncio.run(
        store.save_gap_run(
            GapRun(
                run_id="prior-gap",
                timestamp=datetime(2026, 7, 1, tzinfo=UTC),
                needs=[
                    UnmetNeed(title="Old Need", description="old", current_state="c", why_unmet="w")
                ],
                domain="energy",
            )
        )
    )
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
    pipeline = FakePipeline()
    pipeline.gap_stages = world.stages()  # type: ignore[assignment]
    install_runtime(monkeypatch, pipeline, store, request)
    bucket = FakeBucket()
    install_bucket(monkeypatch, bucket)
    monkeypatch.setattr(_gap_actions, "localise_paths", AsyncMock(side_effect=lambda p, _o, **_: p))
    _runtime.run(_runtime.open_run("u1"))
    return world, bucket


def _run_identify_and_finish(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[int], dict[str, Any]]:
    import _gap_step

    monkeypatch.setattr(_gap_step, "_convert_reservation", lambda *_a: None)
    session = {"profile": _profile().model_dump(), "domain": "energy", "doc_paths": []}
    ctx = FakeDurableContext()
    world.embedder.batches.clear()
    out = _gap_step._handle_gap_analysis(ctx, session, "job-1", "u1", False, "required")
    return [len(b) for b in world.embedder.batches], out


def test_identify_vectors_are_persisted_and_reused_by_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    world, _ = _real_gap_world(tmp_path, ref_count=2, monkeypatch=monkeypatch, request=request)

    sizes, out = _run_identify_and_finish(world, monkeypatch)

    assert sizes[-2:] == [1, 3]
    assert out["ran"] is True


def test_identify_vectors_keep_199_citations_within_200_miss_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    world, _ = _real_gap_world(tmp_path, ref_count=199, monkeypatch=monkeypatch, request=request)

    sizes, _ = _run_identify_and_finish(world, monkeypatch)

    assert sizes[-2:] == [1, 200]


@pytest.mark.protects("profile-documents-reach-the-saas-build")
def test_profile_and_domain_documents_reach_the_saas_graph_build(
    monkeypatch: pytest.MonkeyPatch, request: Any, tmp_path: Path
) -> None:
    import _gap_actions
    import _gap_step
    import _runtime

    world = World(SqliteSessionStore(tmp_path / "s.db"), [_finding(1)])
    fake = FakePipeline()
    fake.gap_stages = world.stages()  # type: ignore[assignment]
    install_runtime(monkeypatch, fake, world.store, request)
    install_bucket(monkeypatch, FakeBucket())
    monkeypatch.setattr(
        _gap_actions,
        "localise_paths",
        AsyncMock(
            side_effect=lambda paths, _o, **_kw: [f"/tmp/{p.rsplit('/', 1)[1]}" for p in paths]
        ),
    )
    monkeypatch.setattr(_gap_step, "_convert_reservation", lambda *_a: None)
    _runtime.run(_runtime.open_run("u1"))
    session = {
        "profile": _profile().model_dump(),
        "domain": "energy",
        "profile_paths": ["uploads/u1/cv.pdf"],
        "doc_paths": ["uploads/u1/patent.pdf"],
    }

    _gap_step._handle_gap_analysis(
        FakeDurableContext(), session, "job-build", "u1", True, "required"
    )

    built_docs = [call.args[0] for call in world.ingest.build.await_args_list]
    assert built_docs
    assert all(docs == ["/tmp/cv.pdf", "/tmp/patent.pdf"] for docs in built_docs)


def test_cut_gap_identify_recovers_identify_vectors_for_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _gap_step
    from _saas_bucket_fakes import CuttingContext

    world, bucket = _real_gap_world(tmp_path, ref_count=2, monkeypatch=monkeypatch, request=request)
    monkeypatch.setattr(_gap_step, "_convert_reservation", lambda *_a: None)
    session = {"profile": _profile().model_dump(), "domain": "energy", "doc_paths": []}
    ctx = CuttingContext(bucket, cut={"gap_identify"})
    world.embedder.batches.clear()

    _gap_step._handle_gap_analysis(ctx, session, "job-cut", "u1", False, "required")

    assert [len(b) for b in world.embedder.batches][-2:] == [1, 3]


def test_gap_identify_412_race_returns_winning_vector_name(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _runtime
    from _budget import Deadline
    from _gap_identify_actions import _gap_identify_action
    from _stage_state import save_stage

    pipeline = FakePipeline()
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    install_bucket(monkeypatch, FakeBucket())
    _runtime.run(_runtime.open_run("u1"))
    _runtime.run(save_stage("job-race", "ontology", {"domain": "energy"}))

    async def _raced_identify(state: dict[str, Any], cache: Any, **_kw: Any) -> Any:
        await save_stage(
            "job-race",
            "identified",
            {"domain": "energy", "_identify_vector_name": "vectors-identify-winner.json"},
        )
        cache.put("loser", [0.0, 1.0])
        return dict(state)

    pipeline.gap_stages.identify = _raced_identify  # type: ignore[method-assign]
    out = _runtime.run(_gap_identify_action("job-race", [], True, Deadline(600)))

    assert out == {"vector_name": "vectors-identify-winner.json"}
