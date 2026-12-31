"""Deferred identification discards: abandoned attempts and conditional-write races."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from _saas_helpers import FakePipeline, _profile, install_runtime
from _saas_stage_fakes import FakeBucket, install_bucket
from _slice_recovery_helpers import ScriptedEmbedder, make_gap_stages

from whitespace.schemas.gap import CandidateGap
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.store.sqlite_store import SqliteSessionStore


def _seed_ontology(stages: Any, job_id: str) -> dict[str, Any]:
    import _runtime
    from _stage_state import save_stage

    prepared = _runtime.run(
        stages.prepare(
            _profile(), "solar", [], keep_findings=False, run_id=job_id, fresh_start=False
        )
    )
    ont = {
        **prepared,
        "run_memory": {**prepared["run_memory"], "prior_texts": ["OldHeat: thermal storage gap"]},
        "findings": [],
        "findings_text": "(no research findings)",
        "ontology": OntologyDefinition().model_dump(mode="json"),
    }
    _runtime.run(save_stage(job_id, "ontology", ont))
    return ont


def _cand(title: str) -> CandidateGap:
    return CandidateGap(
        title=title,
        description="thermal storage gap",
        why_unmet="u",
        evidence=["e"],
        user_fit="f",
        confidence="high",
        source_model="m1",
    )


def test_abandoned_identify_attempt_leaves_no_permanent_discard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _gap_actions
    import _gap_identify_actions
    import _runtime
    from _budget import Deadline

    store = SqliteSessionStore(str(tmp_path / "db.sqlite"))
    _runtime.run(
        store.save_discards(
            "old-run",
            "gap",
            [
                {
                    "title": "OldHeat",
                    "description": "thermal storage gap",
                    "reason": "dup",
                    "domain": "solar",
                }
            ],
        )
    )
    vec_map = {"OldHeat: thermal storage gap": [1.0, 0.0], "Heat: thermal storage gap": [1.0, 0.0]}
    stages = make_gap_stages(
        store,
        ScriptedEmbedder([vec_map]),
        search_findings=[],
        identifier_outputs=[[_cand("Heat")], []],
    )
    pipeline = FakePipeline()
    pipeline.gap_stages = stages
    install_runtime(monkeypatch, pipeline, store, request)
    install_bucket(monkeypatch, FakeBucket())
    _runtime.run(_runtime.open_run("u1"))
    _seed_ontology(stages, "job-id")

    real_save = _gap_identify_actions.save_stage

    async def fail_once(*_a: Any, **_kw: Any) -> bool:
        raise RuntimeError("crash before stage commit")

    monkeypatch.setattr(_gap_identify_actions, "save_stage", fail_once)
    with pytest.raises(RuntimeError, match="crash before stage commit"):
        _runtime.run(_gap_identify_actions._gap_identify_action("job-id", [], True, Deadline(600)))

    monkeypatch.setattr(_gap_identify_actions, "save_stage", real_save)
    _runtime.run(_gap_identify_actions._gap_identify_action("job-id", [], True, Deadline(600)))
    _runtime.run(_gap_actions._gap_finish_action("job-id", [], Deadline(600)))

    titles = [d["title"] for d in _runtime.run(store.list_discards("gap"))]
    assert titles == ["OldHeat"]


def test_winning_identify_discards_are_persisted_at_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _gap_actions
    import _gap_identify_actions
    import _runtime
    from _budget import Deadline

    store = SqliteSessionStore(str(tmp_path / "db.sqlite"))
    vec_map = {"OldHeat: thermal storage gap": [1.0, 0.0], "Heat: thermal storage gap": [1.0, 0.0]}
    stages = make_gap_stages(
        store, ScriptedEmbedder([vec_map]), search_findings=[], identifier_outputs=[[_cand("Heat")]]
    )
    pipeline = FakePipeline()
    pipeline.gap_stages = stages
    install_runtime(monkeypatch, pipeline, store, request)
    install_bucket(monkeypatch, FakeBucket())
    _runtime.run(_runtime.open_run("u1"))
    _seed_ontology(stages, "job-win")

    _runtime.run(_gap_identify_actions._gap_identify_action("job-win", [], True, Deadline(600)))
    assert _runtime.run(store.list_discards("gap")) == []

    _runtime.run(_gap_actions._gap_finish_action("job-win", [], Deadline(600)))
    assert [d["title"] for d in _runtime.run(store.list_discards("gap"))] == ["Heat"]


def test_identify_conditional_write_race_keeps_only_winner_discards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _gap_actions
    import _gap_identify_actions
    import _runtime
    from _budget import Deadline

    store = SqliteSessionStore(str(tmp_path / "db.sqlite"))
    vec_map = {
        "OldHeat: thermal storage gap": [1.0, 0.0],
        "LoserGap: thermal storage gap": [1.0, 0.0],
    }
    stages = make_gap_stages(
        store,
        ScriptedEmbedder([vec_map]),
        search_findings=[],
        identifier_outputs=[[_cand("LoserGap")]],
    )
    pipeline = FakePipeline()
    pipeline.gap_stages = stages
    install_runtime(monkeypatch, pipeline, store, request)
    install_bucket(monkeypatch, FakeBucket())
    _runtime.run(_runtime.open_run("u1"))
    ont = _seed_ontology(stages, "job-race")

    winner_state = {
        **ont,
        "candidates": [],
        "proposed_questions": [],
        "pending_questions": [],
        "gate_flags": {},
        "findings_by_role": {},
        "report": None,
        "revision_round": 0,
        "held_discards": [
            {"title": "WinnerGap", "description": "winner desc", "reason": "dup", "domain": "solar"}
        ],
    }
    real_save = _gap_identify_actions.save_stage

    async def inject_winner_before_save(
        job_id: str, stage: str, state: dict[str, Any], **kw: Any
    ) -> bool:
        await real_save(job_id, stage, winner_state, **kw)
        return await real_save(job_id, stage, state, **kw)

    monkeypatch.setattr(_gap_identify_actions, "save_stage", inject_winner_before_save)
    _runtime.run(_gap_identify_actions._gap_identify_action("job-race", [], True, Deadline(600)))
    _runtime.run(_gap_actions._gap_finish_action("job-race", [], Deadline(600)))

    assert [d["title"] for d in _runtime.run(store.list_discards("gap"))] == ["WinnerGap"]
