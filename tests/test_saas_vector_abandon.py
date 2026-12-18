"""Abandoned vector writes before slice commit must never poison a winning retry."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from _durable_fakes import FakeDurableContext
from _saas_helpers import FakePipeline, _profile, install_runtime
from _saas_stage_fakes import FakeBucket, install_bucket

from whitespace.orchestration._gap_stages import GapStages
from whitespace.orchestration._research_stage import ResearchStage
from whitespace.orchestration.gap_council_graph import GapCouncilGraph
from whitespace.schemas.critique import CriticReport
from whitespace.schemas.gap import GapExploration
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.schemas.research import RawFinding
from whitespace.store.sqlite_store import SqliteSessionStore
from whitespace.tools.dedup import SemanticDeduplicator
from whitespace.tools.normaliser import Normaliser


class _ScriptedEmbedder:
    def __init__(self, script: list[dict[str, list[float]] | Exception]) -> None:
        self._script = list(script)

    async def create_batch(self, texts: list[str]) -> list[list[float]]:
        step = self._script.pop(0) if len(self._script) > 1 else self._script[0]
        if isinstance(step, Exception):
            raise step
        return [step.get(t, [0.0, 1.0]) for t in texts]


def _make_stages(store: SqliteSessionStore, embedder: Any, findings: list[RawFinding]) -> GapStages:
    ident = MagicMock()
    ident.role_name = "gap_identifier_1"
    ident.craft_queries = AsyncMock(return_value=["q1"])
    ident.run = AsyncMock(
        return_value=GapExploration(gaps=[], findings="trail", proposed_questions=[])
    )
    critic = MagicMock()
    critic.run = AsyncMock(return_value=CriticReport(assessments=[], ranking=[]))
    synth = MagicMock()
    synth.run = AsyncMock(return_value=[])
    prior_art = MagicMock()
    prior_art.research = AsyncMock(return_value=findings)
    ingest = MagicMock()
    ingest.infer_ontology = AsyncMock(return_value=OntologyDefinition())
    ingest.item_names = MagicMock(side_effect=lambda _d, docs: [d.title for d in docs])
    ingest.build = AsyncMock(
        return_value=MagicMock(documents_processed=len(findings), failed_files=[], pending=[])
    )
    graphiti = MagicMock()
    graphiti.graphiti.embedder = embedder
    dedup = SemanticDeduplicator(graphiti)
    research = ResearchStage(prior_art, dedup, Normaliser(), ingest, store=store)
    return GapStages(GapCouncilGraph([ident], critic, synth, research), store, dedup)


def _findings() -> list[RawFinding]:
    return [
        RawFinding(
            title="Finding Alpha",
            content="alpha material",
            query="q1",
            source_type="paper",
            source_name="arXiv",
        ),
        RawFinding(
            title="Finding Beta",
            content="beta material",
            query="q1",
            source_type="paper",
            source_name="arXiv",
        ),
    ]


def test_abandoned_identical_vectors_do_not_poison_distinct_retry_vectors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _gap_actions
    import _gap_step
    import _runtime
    import _stage_state

    f1, f2 = _findings()
    identical = {
        "Finding Alpha\nalpha material": [1.0, 0.0],
        "Finding Beta\nbeta material": [1.0, 0.0],
    }
    distinct = {
        "Finding Alpha\nalpha material": [1.0, 0.0],
        "Finding Beta\nbeta material": [0.0, 1.0],
    }

    store = SqliteSessionStore(str(tmp_path / "abandon.sqlite"))
    embedder = _ScriptedEmbedder([identical, distinct])
    stages = _make_stages(store, embedder, [f1, f2])
    pipeline = FakePipeline()
    pipeline.gap_stages = stages
    install_runtime(monkeypatch, pipeline, store, request)
    bucket = FakeBucket()
    install_bucket(monkeypatch, bucket)
    monkeypatch.setattr(_gap_actions, "localise_paths", AsyncMock(return_value=[]))
    monkeypatch.setattr(_gap_step, "_convert_reservation", lambda *_a: None)
    _runtime.run(_runtime.open_run("u1"))

    # Fail the first save_slice call for findings so attempt 1 leaves an abandoned vector object.
    orig_save_slice = _stage_state.save_slice
    failed_once = False

    async def fail_first_findings_slice(
        job_id: str, slice_id: str, decision: dict[str, Any]
    ) -> bool:
        nonlocal failed_once
        if "findings" in slice_id and not failed_once:
            failed_once = True
            raise RuntimeError("crash between save_vectors and save_slice")
        return await orig_save_slice(job_id, slice_id, decision)

    monkeypatch.setattr(_stage_state, "save_slice", fail_first_findings_slice)

    session: dict[str, Any] = {
        "profile": _profile().model_dump(),
        "domain": "solar",
        "doc_paths": [],
    }
    ctx = FakeDurableContext()
    with pytest.raises(RuntimeError, match="crash between save_vectors and save_slice"):
        _gap_step._handle_gap_analysis(ctx, session, "job-c24", "u1", False, "required")

    # Retry on the same durable journal: attempt 2 gets distinct vectors and commits the slice.
    _gap_step._handle_gap_analysis(ctx, session, "job-c24", "u1", False, "required")

    (dedup_key,) = [k for k in bucket.objects if k.endswith("stage-deduped.json")]
    deduped = json.loads(bucket.objects[dedup_key])
    assert deduped["items"] == 2
    vector_keys = [k for k in bucket.objects if "vectors-findings-0-2-" in k]
    assert len(vector_keys) == 2


@pytest.mark.parametrize("first_fails", [False, True])
def test_interrupted_between_vectors_and_slice_uses_winning_retry_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: Any, first_fails: bool
) -> None:
    import _gap_actions
    import _gap_step
    import _runtime
    import _stage_state

    f1, f2 = _findings()
    identical = {
        "Finding Alpha\nalpha material": [1.0, 0.0],
        "Finding Beta\nbeta material": [1.0, 0.0],
    }
    script: list[Any] = (
        [RuntimeError("embedder down"), identical]
        if first_fails
        else [identical, RuntimeError("embedder down")]
    )
    store = SqliteSessionStore(str(tmp_path / f"cut-{first_fails}.sqlite"))
    stages = _make_stages(store, _ScriptedEmbedder(script), [f1, f2])
    pipeline = FakePipeline()
    pipeline.gap_stages = stages
    install_runtime(monkeypatch, pipeline, store, request)
    bucket = FakeBucket()
    install_bucket(monkeypatch, bucket)
    monkeypatch.setattr(_gap_actions, "localise_paths", AsyncMock(return_value=[]))
    monkeypatch.setattr(_gap_step, "_convert_reservation", lambda *_a: None)
    _runtime.run(_runtime.open_run("u1"))

    orig_save_slice = _stage_state.save_slice
    failed_once = False

    async def fail_first_slice(job_id: str, slice_id: str, decision: dict[str, Any]) -> bool:
        nonlocal failed_once
        if "findings" in slice_id and not failed_once:
            failed_once = True
            raise RuntimeError("cut before slice commit")
        return await orig_save_slice(job_id, slice_id, decision)

    monkeypatch.setattr(_stage_state, "save_slice", fail_first_slice)

    session: dict[str, Any] = {
        "profile": _profile().model_dump(),
        "domain": "solar",
        "doc_paths": [],
    }
    ctx = FakeDurableContext()
    with pytest.raises(RuntimeError, match="cut before slice commit"):
        _gap_step._handle_gap_analysis(
            ctx, session, f"job-cut-{first_fails}", "u1", False, "required"
        )

    _gap_step._handle_gap_analysis(ctx, session, f"job-cut-{first_fails}", "u1", False, "required")
    (dedup_key,) = [k for k in bucket.objects if k.endswith("stage-deduped.json")]
    deduped = json.loads(bucket.objects[dedup_key])
    # Winning second attempt is what committed: identical vectors keep 1; failed embed keeps 2.
    expected_items = 1 if first_fails else 2
    assert deduped["items"] == expected_items
