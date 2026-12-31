"""Whatever is damaged of a paused run, the user can finish or replace it, and a result is only
given for the answers that the user sees."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from _paused_run_damage import (
    FIRST,
    OTHER,
    POINTS,
    STAGES,
    checkpoint_damage,
    damaged_copy,
    finish_as_user,
    open_run,
    pause_at,
    real_halves,
    store_damage,
)

from whitespace.agents._orchestrator_question_actions import guard_new_run
from whitespace.agents._orchestrator_session import AnalysisSession

_ENDINGS = (
    "Gap analysis complete",
    "Ideation complete",
    "The run cannot continue. Start a new run.",
    "No questions are waiting for an answer.",
)


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("point", POINTS)
async def test_an_undamaged_run_finishes(tmp_path: Path, stage: str, point: str) -> None:
    halves = await real_halves(tmp_path, stage)
    await pause_at(tmp_path / "run", point, halves)

    text, sent = await finish_as_user(open_run(tmp_path / "run", halves))

    assert " complete. " in text
    assert sent == halves.used == (FIRST if "finished" in point else OTHER)


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("point", POINTS)
@pytest.mark.parametrize("damages", [checkpoint_damage, store_damage])
async def test_no_damage_keeps_the_user_waiting(
    tmp_path: Path, stage: str, point: str, damages: Callable[..., Any]
) -> None:
    halves = await real_halves(tmp_path, stage)
    await pause_at(tmp_path / "saved", point, halves)
    used, faults = halves.used, []
    turn = STAGES.index(stage) * len(POINTS) + POINTS.index(point)

    for number, (name, damage) in enumerate(damages(tmp_path / "saved", turn)):
        halves.used = used
        folder = damaged_copy(tmp_path / "saved", tmp_path / str(number), damage)
        pipeline = open_run(folder, halves)
        try:
            text, sent = await finish_as_user(pipeline)
            assert not text or text.startswith(_ENDINGS) or text.endswith(_ENDINGS), text
            assert " complete. " not in text or sent == halves.used, f"{sent} != {halves.used}"
            assert await guard_new_run(pipeline, AnalysisSession()) is None  # type: ignore[arg-type]
        except Exception as error:
            faults.append(f"{name}: {type(error).__name__} {str(error).splitlines()[0][:150]}")

    assert faults == []


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("damages", [checkpoint_damage, store_damage])
async def test_a_fresh_start_replaces_any_damaged_run(
    tmp_path: Path, stage: str, damages: Callable[..., Any]
) -> None:
    halves = await real_halves(tmp_path, stage)
    await pause_at(tmp_path / "saved", "finished", halves)
    faults = []

    for number, (name, damage) in enumerate(damages(tmp_path / "saved", 0)):
        folder = damaged_copy(tmp_path / "saved", tmp_path / str(number), damage)
        pipeline = open_run(folder, halves)
        try:
            session = AnalysisSession(fresh_start=True)
            assert await guard_new_run(pipeline, session) is None  # type: ignore[arg-type]
            assert await pipeline.pending_questions() is None
        except Exception as error:
            faults.append(f"{name}: {type(error).__name__} {str(error).splitlines()[0][:150]}")

    assert faults == []
