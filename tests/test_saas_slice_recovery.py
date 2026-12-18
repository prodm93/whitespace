"""Replay consistency for committed embedding slice decisions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from _saas_helpers import FakePipeline, _profile, install_runtime
from _saas_stage_fakes import CuttingContext, FakeBucket, install_bucket
from _slice_recovery_helpers import ScriptedEmbedder, make_gap_stages

from whitespace.schemas.gap import CandidateGap
from whitespace.schemas.research import RawFinding
from whitespace.store.sqlite_store import SqliteSessionStore


@pytest.mark.parametrize("first_succeeds", [True, False])
def test_findings_embed_cut_after_write_preserves_committed_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: Any, first_succeeds: bool
) -> None:
    import _gap_actions
    import _gap_step
    import _runtime

    store = SqliteSessionStore(str(tmp_path / "db.sqlite"))
    f1 = RawFinding(
        title="Solar Cell A",
        content="perovskite tandem efficiency",
        query="q1",
        source_type="paper",
        source_name="arXiv",
    )
    f2 = RawFinding(
        title="Solar Cell B",
        content="perovskite tandem efficiency duplicate",
        query="q1",
        source_type="paper",
        source_name="arXiv",
    )
    same_vec = {
        "Solar Cell A\nperovskite tandem efficiency": [1.0, 0.0],
        "Solar Cell B\nperovskite tandem efficiency duplicate": [1.0, 0.0],
    }
    script: list[Any] = (
        [same_vec, RuntimeError("embedder down")]
        if first_succeeds
        else [RuntimeError("embedder down"), same_vec]
    )
    embedder = ScriptedEmbedder(script)
    stages = make_gap_stages(store, embedder, search_findings=[f1, f2], identifier_outputs=[[]])
    pipeline = FakePipeline()
    pipeline.gap_stages = stages
    install_runtime(monkeypatch, pipeline, store, request)
    bucket = FakeBucket()
    install_bucket(monkeypatch, bucket)
    monkeypatch.setattr(_gap_actions, "localise_paths", AsyncMock(return_value=[]))
    monkeypatch.setattr(_gap_step, "_convert_reservation", lambda *_a: None)
    _runtime.run(_runtime.open_run("u1"))

    ctx = CuttingContext(bucket, cut={"gap_embed_findings_1"})
    session = {"profile": _profile().model_dump(), "domain": "solar", "doc_paths": []}
    _gap_step._run_gap_steps(ctx, session, "job-f", False)

    (dedup_key,) = [k for k in bucket.objects if k.endswith("stage-deduped.json")]
    deduped = json.loads(bucket.objects[dedup_key])
    expected_count = 1 if first_succeeds else 2
    assert len(deduped["findings"]) == expected_count
    assert embedder.calls == 1


@pytest.mark.parametrize("first_succeeds", [True, False])
def test_history_embed_cut_after_write_preserves_committed_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: Any, first_succeeds: bool
) -> None:
    import _gap_actions
    import _gap_step
    import _runtime

    store = SqliteSessionStore(str(tmp_path / "db.sqlite"))
    _runtime.run(
        store.save_discards(
            "old-run",
            "gap",
            [
                {
                    "title": "Heat",
                    "description": "thermal storage gap",
                    "reason": "dup",
                    "domain": "solar",
                }
            ],
        )
    )
    cand = CandidateGap(
        title="Heat",
        description="thermal storage gap",
        why_unmet="u",
        evidence=["e"],
        user_fit="f",
        confidence="high",
        source_model="m1",
    )
    vec_map = {"Heat: thermal storage gap": [1.0, 0.0], "solar": [1.0, 0.0]}
    script: list[Any] = (
        [vec_map, RuntimeError("embedder down")]
        if first_succeeds
        else [RuntimeError("embedder down"), vec_map]
    )
    embedder = ScriptedEmbedder(script)
    stages = make_gap_stages(store, embedder, search_findings=[], identifier_outputs=[[cand]])
    pipeline = FakePipeline()
    pipeline.gap_stages = stages
    install_runtime(monkeypatch, pipeline, store, request)
    bucket = FakeBucket()
    install_bucket(monkeypatch, bucket)
    monkeypatch.setattr(_gap_actions, "localise_paths", AsyncMock(return_value=[]))
    monkeypatch.setattr(_gap_step, "_convert_reservation", lambda *_a: None)
    _runtime.run(_runtime.open_run("u1"))

    ctx = CuttingContext(bucket, cut={"gap_embed_history_1"})
    session = {"profile": _profile().model_dump(), "domain": "solar", "doc_paths": []}
    result = _gap_step._run_gap_steps(ctx, session, "job-h", False)

    expected_needs = 0 if first_succeeds else 1
    assert len(result["session_updates"]["need_titles"]) == expected_needs
    assert embedder.calls == 1


def test_zero_progress_slice_then_second_slice_uses_distinct_decision(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _budget
    import _gap_actions
    import _runtime
    from _durable_fakes import FakeDurableContext
    from _stage_state import save_stage

    pipeline = FakePipeline()
    calls: list[int] = []

    async def fake_embed(_state: dict[str, Any], start: int, *, seconds: float) -> dict[str, Any]:
        calls.append(start)
        if len(calls) == 1:
            return {"next": 0, "done": False, "vectors": {}, "failed": False}
        return {"next": 2, "done": True, "vectors": {"a": [1.0], "b": [0.0]}, "failed": False}

    pipeline.gap_stages = MagicMock(embed=AsyncMock(side_effect=fake_embed))
    install_runtime(monkeypatch, pipeline, MagicMock(), request)
    bucket = FakeBucket()
    install_bucket(monkeypatch, bucket)
    _runtime.run(_runtime.open_run("u1"))
    _runtime.run(save_stage("job-zp", "prepared", {"embed_texts": ["a", "b"]}))

    ctx = FakeDurableContext()
    results = _budget.run_slices(
        ctx,
        "gap_embed_history",
        lambda b, d: _gap_actions._gap_embed_action("job-zp", "history", "prepared", b, d),
    )

    assert len(results) == 2
    assert results[0]["done"] is False and results[0]["next"] == 0
    assert results[1]["done"] is True and results[1]["next"] == 2
    assert calls == [0, 0]
