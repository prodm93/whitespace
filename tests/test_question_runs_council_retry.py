"""Retries of a paused run through the real gap council: a critic kill is stored once."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from _gap_council_runs import initial_state, kill_x_then, real_council
from _question_retry_helpers import FIRST, OTHER, FailOnce
from _question_runs_helpers import make_record

from whitespace.orchestration._council_halves import GapHalves
from whitespace.orchestration._gap_council_state import dump_mid_state
from whitespace.orchestration._question_pause import QuestionPauseShell
from whitespace.orchestration._question_runs import QuestionRuns
from whitespace.orchestration._question_types import AnswersLocked
from whitespace.store.sqlite_store import SqliteSessionStore


async def _real_council_runs(tmp_path: Path, store: SqliteSessionStore, critic_report: Any) -> Any:
    await store.save_question_records([make_record("q-1")])
    council, critic, synthesiser = real_council(store, critic_report)
    halves = GapHalves(council)
    runs = QuestionRuns(store, QuestionPauseShell(str(tmp_path / "cp.db")), halves, halves)
    await runs.start("gap", "job-1", dump_mid_state(initial_state()))
    return runs, critic, synthesiser


async def test_a_kill_from_a_failed_attempt_is_never_stored(tmp_path: Path) -> None:
    store = SqliteSessionStore(tmp_path / "s.db")
    runs, _, synthesiser = await _real_council_runs(tmp_path, store, kill_x_then(keep_after=True))
    synthesiser.run.side_effect = [RuntimeError("synthesis failed"), synthesiser.run.return_value]
    with pytest.raises(RuntimeError, match="synthesis failed"):
        await runs.resume(FIRST)
    assert await store.list_discards() == []

    await runs.resume(OTHER)

    assert await store.get_gap_run("job-1") is not None
    assert await store.list_discards() == []


async def test_a_kill_is_stored_once_and_edited_answers_are_refused_after_compute(
    tmp_path: Path,
) -> None:
    store = FailOnce(tmp_path / "s.db", "save_discards")
    runs, critic, _ = await _real_council_runs(tmp_path, store, kill_x_then(keep_after=False))
    with pytest.raises(OSError, match="save_discards failed"):
        await runs.resume(FIRST)

    with pytest.raises(AnswersLocked):
        await runs.resume(OTHER)
    assert critic.run.await_count == 1
    await runs.resume(FIRST)

    discards = await store.list_discards("gap")
    assert [(d["title"], d["reason"]) for d in discards] == [
        ("Kiln sealing", "Covered by US1234567")
    ]
    assert len(await store.list_gap_runs()) == 1
