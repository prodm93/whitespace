"""A paused run is only continued when its saved progress is its own and fits its row."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from _ideation_evidence_helpers import need
from _paused_run_damage import (
    FIRST,
    OTHER,
    POINTS,
    STAGES,
    open_run,
    pause_at,
    read_checkpoint,
    real_halves,
    submit,
    write_checkpoint,
)

from whitespace.schemas.idea import IdeationProposal
from whitespace.store.base import GapRun, IdeaRun
from whitespace.store.sqlite_store import SqliteSessionStore

_DAMAGED = "The saved progress of this run is damaged. The run cannot continue. Start a new run."
_FINISHED = ("finished", "finished unmarked")


def _change(folder: Path, *path: Any, to: Any) -> None:
    """Put ``to`` at ``path`` in the values that the last step saved, or lose the value there."""
    whole = read_checkpoint(folder)
    holder = whole["channel_values"]
    for key in path[:-1]:
        holder = holder[key]
    if to is None:
        del holder[path[-1]]
    else:
        holder[path[-1]] = to
    write_checkpoint(folder, whole)


async def _save_other_run(folder: Path, stage: str) -> Any:
    """Another run that is already stored under ``other-job``."""
    store = SqliteSessionStore(folder / "s.db")
    now = datetime(2026, 12, 1, tzinfo=UTC)
    if stage == "gap":
        run: Any = GapRun(run_id="other-job", timestamp=now, needs=[need("Kept")], domain="energy")
        await store.save_gap_run(run)
        return run
    proposal = IdeationProposal(
        title="Kept",
        problem_statement="p",
        technical_approach="t",
        why_this_person="w",
        differentiation_from_prior_art="d",
        limitations="l",
    )
    run = IdeaRun(
        run_id="other-job",
        gap_run_id="gap-1",
        selected_need_titles=["Heat"],
        timestamp=now,
        proposals=[proposal],
        job_id="other-job",
    )
    await store.save_idea_run(run)
    return run


async def _stored(folder: Path, stage: str) -> list[Any]:
    store = SqliteSessionStore(folder / "s.db")
    return list(await (store.list_gap_runs() if stage == "gap" else store.list_idea_runs()))


async def _answers(folder: Path) -> dict[str, str]:
    records = await SqliteSessionStore(folder / "s.db").list_question_records()
    return {record.question_id: record.answer for record in records}


async def _assert_closed(
    folder: Path, halves: Any, answers: dict[str, str], message: str = _DAMAGED
) -> None:
    pipeline = open_run(folder, halves)
    assert await submit(pipeline, answers) == message
    assert await pipeline.pending_questions() is None


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("point", POINTS)
async def test_progress_that_names_another_run_never_changes_that_run(
    tmp_path: Path, stage: str, point: str
) -> None:
    halves = await real_halves(tmp_path, stage)
    folder = tmp_path / "run"
    await pause_at(folder, point, halves)
    other, used = await _save_other_run(folder, stage), halves.used
    _change(folder, "result" if point in _FINISHED else "mid", "run_id", to="other-job")

    await _assert_closed(folder, halves, FIRST)

    assert await _stored(folder, stage) == [other]
    assert halves.used == used, "the council ran for another run"


@pytest.mark.parametrize("point", POINTS)
@pytest.mark.parametrize("where", ["mid", "result"])
async def test_proposals_are_never_stored_for_another_gap_run(
    tmp_path: Path, point: str, where: str
) -> None:
    if where == "result" and point not in _FINISHED:
        return
    halves = await real_halves(tmp_path, "ideation")
    folder = tmp_path / "run"
    await pause_at(folder, point, halves)
    _change(folder, where, "gap_run_id", to="gap-1")

    await _assert_closed(folder, halves, FIRST)

    assert await _stored(folder, "ideation") == []


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("point", _FINISHED)
@pytest.mark.parametrize("sent", ["Below 90 C", "CHANGED"])
async def test_a_result_is_not_given_for_an_answer_that_was_changed_later(
    tmp_path: Path, stage: str, point: str, sent: str
) -> None:
    halves = await real_halves(tmp_path, stage)
    folder = tmp_path / "run"
    await pause_at(folder, point, halves)
    _change(folder, "answers", 0, "answer", to="CHANGED")

    message = _DAMAGED.replace("progress of this run is", "questions of this run are")
    await _assert_closed(folder, halves, {**FIRST, "q-1": sent}, message)

    assert await _stored(folder, stage) == []
    assert await _answers(folder) == FIRST


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("sent", [FIRST, OTHER])
async def test_a_finished_run_that_lost_its_result_does_not_run_again(
    tmp_path: Path, stage: str, sent: dict[str, str]
) -> None:
    halves = await real_halves(tmp_path, stage)
    folder = tmp_path / "run"
    await pause_at(folder, "finished", halves)
    _change(folder, "result", to=None)
    halves.used = None

    await _assert_closed(folder, halves, sent)

    assert halves.used is None and await _stored(folder, stage) == []
    assert await _answers(folder) == FIRST


@pytest.mark.parametrize("stage", STAGES)
async def test_a_row_from_before_the_run_ids_were_kept_still_finishes(
    tmp_path: Path, stage: str
) -> None:
    halves = await real_halves(tmp_path, stage)
    folder = tmp_path / "run"
    await pause_at(folder, "finished", halves)
    store = SqliteSessionStore(folder / "s.db")
    pause = await store.get_pending_pause()
    assert pause is not None
    asked = [q.model_copy(update={"status": "pending", "answer": ""}) for q in pause.questions]
    older = pause.model_copy(update={"questions": asked, "gap_run_id": None})
    await store.save_pending_pause(older)

    assert " complete. " in await submit(open_run(folder, halves), FIRST)
