"""Timestamp and latest-run order preservation when replaying older completions."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from _completion_helpers import gap_state, idea_state, install_bounded_dynamo

from whitespace.orchestration._gap_stage_finish import finish_gap_stage
from whitespace.orchestration._ideation_stages import IdeationStages
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.idea import IdeationProposal
from whitespace.store.sqlite_store import SqliteSessionStore


@pytest.mark.parametrize("backend", ["sqlite", "dynamo"])
async def test_replaying_older_gap_completion_preserves_timestamp_and_latest_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    store: Any
    if backend == "sqlite":
        store = SqliteSessionStore(str(tmp_path / "ts_gap.db"))
    else:
        store, _ = install_bounded_dynamo(monkeypatch)

    dedup = MagicMock()
    dedup.cached.return_value.__enter__ = MagicMock(return_value=None)
    dedup.cached.return_value.__exit__ = MagicMock(return_value=False)

    c1 = MagicMock(
        run_second_half=AsyncMock(
            return_value=(
                [UnmetNeed(title="Need 1", description="d", current_state="c", why_unmet="w")],
                [],
            )
        )
    )
    c2 = MagicMock(
        run_second_half=AsyncMock(
            return_value=(
                [UnmetNeed(title="Need 2", description="d", current_state="c", why_unmet="w")],
                [],
            )
        )
    )

    await finish_gap_stage(c1, store, dedup, gap_state("run-1"))
    run1_initial = await store.get_gap_run("run-1")
    assert run1_initial is not None
    await asyncio.sleep(0.02)

    await finish_gap_stage(c2, store, dedup, gap_state("run-2"))
    await asyncio.sleep(0.02)

    await finish_gap_stage(c1, store, dedup, gap_state("run-1"))

    run1_after = await store.get_gap_run("run-1")
    latest = await store.get_latest_gap_run()
    assert run1_after is not None and latest is not None
    assert run1_after.timestamp == run1_initial.timestamp
    assert latest.run_id == "run-2"


@pytest.mark.parametrize("backend", ["sqlite", "dynamo"])
async def test_replaying_older_idea_completion_preserves_timestamp_and_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    store: Any
    if backend == "sqlite":
        store = SqliteSessionStore(str(tmp_path / "ts_idea.db"))
    else:
        store, _ = install_bounded_dynamo(monkeypatch)

    p1 = IdeationProposal(
        title="Idea 1",
        problem_statement="p",
        technical_approach="t",
        why_this_person="y",
        differentiation_from_prior_art="d",
        limitations="l",
    )
    p2 = p1.model_copy(update={"title": "Idea 2"})
    s1 = IdeationStages(
        MagicMock(run_second_half=AsyncMock(return_value=([p1], []))), store, AsyncMock()
    )
    s2 = IdeationStages(
        MagicMock(run_second_half=AsyncMock(return_value=([p2], []))), store, AsyncMock()
    )

    await s1.finish(idea_state(), run_id="idea-1", gap_run_id="g1", job_id="j1")
    idea1_initial = await store.get_idea_run("idea-1")
    assert idea1_initial is not None
    await asyncio.sleep(0.02)

    await s2.finish(idea_state(), run_id="idea-2", gap_run_id="g1", job_id="j2")
    await asyncio.sleep(0.02)

    await s1.finish(idea_state(), run_id="idea-1", gap_run_id="g1", job_id="j1")

    idea1_after = await store.get_idea_run("idea-1")
    listed = await store.list_idea_runs()
    assert idea1_after is not None
    assert idea1_after.timestamp == idea1_initial.timestamp
    assert [r.run_id for r in listed] == ["idea-2", "idea-1"]
