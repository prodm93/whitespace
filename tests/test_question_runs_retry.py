"""Retries of a paused run: the second half failed, or storing its result failed."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from _question_retry_helpers import FIRST, OTHER, FailOnce, answer_of
from _question_runs_helpers import DISCARD, make_record, make_runs

from whitespace.orchestration._question_types import AnswersLocked, pending_view

_DISCARD_B = {**DISCARD, "title": "Kill B"}


async def test_a_failed_second_half_accepts_edited_answers_on_retry(tmp_path: Path) -> None:
    runs, store, halves, _ = await make_runs(tmp_path, [make_record("q-1")], failures=1)
    await runs.start("gap", "job-1", {"run_id": "job-1"})
    with pytest.raises(RuntimeError, match="second half failed"):
        await runs.resume(FIRST)
    assert await store.get_pending_pause() is not None
    assert await answer_of(store) == "Pouch cells"

    await runs.resume(OTHER)

    assert await answer_of(store) == "Prismatic cells"
    assert halves.second_answers[-1][0]["answer"] == "Prismatic cells"


async def _failed_finalisation(tmp_path: Path, method: str, **kwargs: Any) -> Any:
    store = FailOnce(tmp_path / "s.db", method, kwargs.pop("nth", 1))
    runs, store, halves, shell = await make_runs(
        tmp_path, [make_record("q-1")], store=store, **kwargs
    )
    await runs.start("gap", "job-1", {"run_id": "job-1"})
    with pytest.raises(OSError, match=f"{method} failed"):
        await runs.resume(FIRST)
    return runs, store, halves


async def test_a_failed_run_save_completes_on_a_retry_with_the_same_answers(
    tmp_path: Path,
) -> None:
    runs, store, halves = await _failed_finalisation(tmp_path, "save_gap_run")

    await runs.resume(FIRST)

    assert await store.get_gap_run("job-1") is not None
    assert await store.get_pending_pause() is None
    assert len(halves.second_answers) == 1


async def test_a_failed_run_save_refuses_edited_answers(tmp_path: Path) -> None:
    runs, store, halves = await _failed_finalisation(tmp_path, "save_gap_run")

    with pytest.raises(AnswersLocked):
        await runs.resume(OTHER)

    assert await answer_of(store) == "Pouch cells"
    assert len(halves.second_answers) == 1
    await runs.resume(FIRST)
    assert await store.get_gap_run("job-1") is not None


async def test_a_failed_row_delete_completes_without_duplicates(tmp_path: Path) -> None:
    runs, store, _ = await _failed_finalisation(
        tmp_path, "delete_pending_pause", discards=[DISCARD]
    )

    await runs.resume(FIRST)

    assert await store.get_pending_pause() is None
    assert len(await store.list_gap_runs()) == 1
    assert [d["title"] for d in await store.list_discards("gap")] == ["Kill A"]


async def test_a_failed_computed_flag_still_locks_answers_on_the_next_retry(
    tmp_path: Path,
) -> None:
    runs, store, _ = await _failed_finalisation(tmp_path, "save_pending_pause", nth=2)
    view = await pending_view(store)
    assert view is not None and view.editable is True

    with pytest.raises(AnswersLocked):
        await runs.resume(OTHER)

    view = await pending_view(store)
    assert view is not None and view.editable is False


async def test_a_failed_discard_save_stores_nothing_then_completes_once(tmp_path: Path) -> None:
    runs, store, halves = await _failed_finalisation(
        tmp_path, "save_discards", discards=[DISCARD, _DISCARD_B]
    )
    assert await store.get_pending_pause() is not None
    assert await store.list_discards() == []
    assert await store.get_gap_run("job-1") is None

    await runs.resume(FIRST)

    assert sorted(d["title"] for d in await store.list_discards("gap")) == ["Kill A", "Kill B"]
    assert len(await store.list_gap_runs()) == 1
    assert await store.get_pending_pause() is None
    assert len(halves.second_answers) == 1


async def test_a_failed_discard_save_refuses_edited_answers(tmp_path: Path) -> None:
    runs, store, halves = await _failed_finalisation(
        tmp_path, "save_discards", discards=[DISCARD, _DISCARD_B]
    )

    with pytest.raises(AnswersLocked):
        await runs.resume(OTHER)

    assert len(halves.second_answers) == 1
    assert await answer_of(store) == "Pouch cells"
    assert await store.list_discards() == []
    await runs.resume(FIRST)
    assert sorted(d["title"] for d in await store.list_discards("gap")) == ["Kill A", "Kill B"]


async def test_a_failed_run_save_after_stored_discards_keeps_them_single(tmp_path: Path) -> None:
    runs, store, _ = await _failed_finalisation(tmp_path, "save_gap_run", discards=[DISCARD])

    with pytest.raises(AnswersLocked):
        await runs.resume(OTHER)
    await runs.resume(FIRST)

    assert [d["title"] for d in await store.list_discards("gap")] == ["Kill A"]
    assert await store.get_gap_run("job-1") is not None
