"""Replaying older completions must keep discard timestamps and 40-item prompt windows stable."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from _completion_helpers import gap_state, idea_state, install_bounded_dynamo

from whitespace.orchestration._gap_history import assemble_gap_memory, read_history
from whitespace.orchestration._gap_stage_finish import finish_gap_stage
from whitespace.orchestration._ideation_stages import IdeationStages
from whitespace.orchestration._memory import load_ideation_negatives
from whitespace.store.sqlite_store import SqliteSessionStore


@pytest.mark.parametrize("backend", ["sqlite", "dynamo"])
async def test_replaying_old_completion_keeps_40_item_discard_prompt_windows_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    store: Any
    if backend == "sqlite":
        store = SqliteSessionStore(str(tmp_path / "discards.sqlite"))
    else:
        store, _ = install_bounded_dynamo(monkeypatch)

    dedup = MagicMock()
    dedup.cached.return_value.__enter__ = MagicMock(return_value=None)
    dedup.cached.return_value.__exit__ = MagicMock(return_value=False)
    old_gap = MagicMock(
        run_second_half=AsyncMock(
            return_value=(
                [],
                [{"title": "OldGap", "description": "d", "reason": "r", "domain": "solar"}],
            )
        )
    )
    old_idea = IdeationStages(
        MagicMock(
            run_second_half=AsyncMock(
                return_value=(
                    [],
                    [{"title": "OldIdea", "description": "d", "reason": "r", "domain": "solar"}],
                )
            )
        ),
        store,
        AsyncMock(return_value="ctx"),
    )
    await finish_gap_stage(old_gap, store, dedup, gap_state("old-gap"))
    await old_idea.finish(idea_state(), run_id="old-idea", gap_run_id="old-gap", job_id="j0")
    await asyncio.sleep(0.01)

    for i in range(40):
        await store.save_discards(
            f"new-g-{i}",
            "gap",
            [{"title": f"NewGap-{i}", "description": "d", "reason": "r", "domain": "solar"}],
        )
        await store.save_discards(
            f"new-i-{i}",
            "idea",
            [{"title": f"NewIdea-{i}", "description": "d", "reason": "r", "domain": "solar"}],
        )
        await asyncio.sleep(0.001)

    gap_mem_before = (
        await assemble_gap_memory(await read_history(store), "solar", dedup, score_neighbours=False)
    ).memory
    idea_neg_before = await load_ideation_negatives(store)

    await finish_gap_stage(old_gap, store, dedup, gap_state("old-gap"))
    await old_idea.finish(idea_state(), run_id="old-idea", gap_run_id="old-gap", job_id="j0")

    gap_mem_after = (
        await assemble_gap_memory(await read_history(store), "solar", dedup, score_neighbours=False)
    ).memory
    idea_neg_after = await load_ideation_negatives(store)
    assert gap_mem_after == gap_mem_before
    assert idea_neg_after == idea_neg_before
    assert "OldGap" not in gap_mem_after
    assert "OldIdea" not in idea_neg_after


async def test_sqlite_interrupted_old_discard_replay_does_not_displace_newer_discards(
    tmp_path: Path,
) -> None:
    store = SqliteSessionStore(str(tmp_path / "interrupted.sqlite"))
    dedup = MagicMock()
    dedup.cached.return_value.__enter__ = MagicMock(return_value=None)
    dedup.cached.return_value.__exit__ = MagicMock(return_value=False)
    old_gap = MagicMock(
        run_second_half=AsyncMock(
            return_value=(
                [],
                [{"title": "OldGap", "description": "d", "reason": "r", "domain": "solar"}],
            )
        )
    )

    real_save = store.save_discards
    store.save_discards = AsyncMock(side_effect=RuntimeError("cut before discards"))  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="cut before discards"):
        await finish_gap_stage(old_gap, store, dedup, gap_state("old-gap"))
    store.save_discards = real_save  # type: ignore[method-assign]
    await asyncio.sleep(0.01)

    for i in range(40):
        await store.save_discards(
            f"new-{i}",
            "gap",
            [{"title": f"NewGap-{i}", "description": "d", "reason": "r", "domain": "solar"}],
        )
        await asyncio.sleep(0.001)

    await finish_gap_stage(old_gap, store, dedup, gap_state("old-gap"))
    mem = (
        await assemble_gap_memory(await read_history(store), "solar", dedup, score_neighbours=False)
    ).memory
    assert "OldGap" not in mem
    assert "NewGap-39" in mem
