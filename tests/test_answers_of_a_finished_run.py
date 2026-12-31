"""A run that finished is only continued with the answers that its result came from."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from _paused_run_damage import (
    FIRST,
    OTHER,
    STAGES,
    finish_as_user,
    open_run,
    pause_at,
    read_checkpoint,
    real_halves,
    shown,
    submit,
    write_checkpoint,
)
from langgraph.checkpoint.base import id as checkpoint_ids
from test_question_api import _app, _client

from whitespace.agents._orchestrator_question_actions import ANSWERS_LOCKED
from whitespace.orchestration._question_types import pending_view
from whitespace.schemas.question import QuestionRecord
from whitespace.store.sqlite_store import SqliteSessionStore

_CLOSED = " The run cannot continue. Start a new run."


def _change(folder: Path, name: str, statement: str, *values: Any) -> None:
    with sqlite3.connect(folder / name) as db:
        db.execute(statement, values)
    db.close()


def _spoil_first_question(folder: Path, value: str = "'{}'") -> None:
    damage = f"UPDATE questions SET record_json = {value} WHERE question_id = 'q-1'"
    _change(folder, "s.db", damage)


async def _records(folder: Path) -> dict[str, QuestionRecord]:
    records = await SqliteSessionStore(folder / "s.db").list_question_records()
    return {record.question_id: record for record in records}


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("point", ["finished", "finished unmarked"])
@pytest.mark.parametrize(
    "damage", ["", "'{}'", "json_set(record_json, '$.answer', 'Another', '$.status', 'answered')"]
)
async def test_other_answers_are_refused_and_the_used_ones_shown(
    tmp_path: Path, stage: str, point: str, damage: str
) -> None:
    halves = await real_halves(tmp_path, stage)
    folder = tmp_path / "run"
    await pause_at(folder, point, halves)
    if damage:
        _spoil_first_question(folder, damage)
    pipeline = open_run(folder, halves)

    assert await submit(pipeline, OTHER) == ANSWERS_LOCKED

    assert pipeline._store is not None
    view = await pending_view(pipeline._store)
    assert view is not None and not view.editable
    assert shown(view) == FIRST
    assert "Aluminium" not in {record.answer for record in (await _records(folder)).values()}
    text, sent = await finish_as_user(pipeline)
    assert " complete. " in text and sent == FIRST


async def test_the_api_shows_the_used_answer_of_a_damaged_question(tmp_path: Path) -> None:
    await pause_at(tmp_path / "run", "finished", await real_halves(tmp_path, "gap"))
    _spoil_first_question(tmp_path / "run")
    app = _app(tmp_path)
    app.state.store = SqliteSessionStore(tmp_path / "run" / "s.db")

    async with await _client(app) as client:
        response = await client.get("/api/runs/latest")
    pending = response.json()["pending_questions"]

    assert pending["editable"] is False
    answers = [(q["question"], q["status"], q["answer"]) for q in pending["questions"]]
    assert answers == [
        ("Question q-1?", "answered", "Below 90 C"),
        ("Question q-2?", "skipped", ""),
    ]


@pytest.mark.parametrize("answers", [None, [], [{"question_id": "q-1"}], "other", "one"])
async def test_a_result_with_unknown_answers_is_not_given(tmp_path: Path, answers: Any) -> None:
    halves = await real_halves(tmp_path, "gap")
    folder = tmp_path / "run"
    await pause_at(folder, "finished", halves)
    if answers == "one":
        answers = [{"question_id": "q-1", "status": "answered", "answer": "Below 90 C"}]
    _set_saved(folder, "answers", answers)
    pipeline = open_run(folder, halves)

    text = await submit(pipeline, OTHER)

    assert text in (
        f"The saved progress of this run is damaged.{_CLOSED}",
        f"The saved questions of this run are damaged.{_CLOSED}",
    )
    assert await pipeline.pending_questions() is None
    assert {key: record.answer for key, record in (await _records(folder)).items()} == FIRST


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("point", ["finished", "finished unmarked"])
@pytest.mark.parametrize(
    "change", [{"answer": ""}, {"answer": "  "}, {"status": "skipped"}, {"status": "expired"}]
)
async def test_a_used_answer_that_no_form_can_send_closes_the_run(
    tmp_path: Path, stage: str, point: str, change: dict[str, str]
) -> None:
    halves = await real_halves(tmp_path, stage)
    folder = tmp_path / "run"
    await pause_at(folder, point, halves)
    (first, second) = read_checkpoint(folder)["channel_values"]["answers"]
    _set_saved(folder, "answers", [{**first, **change}, second])
    pipeline = open_run(folder, halves)

    text = await submit(pipeline, OTHER)

    assert text == f"The saved questions of this run are damaged.{_CLOSED}"
    assert await pipeline.pending_questions() is None
    assert {key: record.answer for key, record in (await _records(folder)).items()} == FIRST


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("point", ["awaiting", "failed"])
async def test_new_answers_are_kept_when_the_saved_questions_differ(
    tmp_path: Path, stage: str, point: str
) -> None:
    halves = await real_halves(tmp_path, stage)
    folder = tmp_path / "run"
    await pause_at(folder, point, halves)
    (asked, _) = (await halves.first({}))["pending_questions"]
    _set_saved(folder, "mid", {**halves.saved, "pending_questions": [asked]})

    assert (await submit(open_run(folder, halves), OTHER)).endswith(f" damaged.{_CLOSED}")

    assert {key: record.answer for key, record in (await _records(folder)).items()} == OTHER


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("point", ["awaiting", "failed"])
async def test_a_clock_that_was_set_back_does_not_bring_back_older_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, point: str
) -> None:
    halves = await real_halves(tmp_path, stage)
    folder = tmp_path / "run"
    await pause_at(folder, point, halves)
    if point == "failed":
        older = [{"question_id": key, "status": "answered", "answer": "Older"} for key in FIRST]
        _set_saved(folder, "answers", older)
    pipeline = open_run(folder, halves)
    _set_clock_back(monkeypatch)

    halves.fails = True
    await submit(pipeline, FIRST)
    halves.fails = False
    text = await submit(pipeline, OTHER)

    assert " complete. " in text and halves.used == OTHER
    assert {key: record.answer for key, record in (await _records(folder)).items()} == OTHER
    assert await pipeline.pending_questions() is None


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("point", ["awaiting", "failed"])
async def test_a_result_that_was_not_stored_after_a_change_of_the_clock_keeps_its_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, point: str
) -> None:
    halves = await real_halves(tmp_path, stage)
    folder = tmp_path / "run"
    await pause_at(folder, point, halves)
    _set_clock_back(monkeypatch)
    with monkeypatch.context() as patched:
        patched.setattr(SqliteSessionStore, f"save_{_RUN[stage]}_run", _fails)
        assert "disk is full" in await submit(open_run(folder, halves), OTHER)

    text, sent = await finish_as_user(open_run(folder, halves))

    assert " complete. " in text and sent == halves.used


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("point", ["awaiting", "failed"])
@pytest.mark.parametrize("mid", [None, {"run_id": "job-1"}, "no key", "another question"])
async def test_a_run_without_its_saved_state_or_questions_is_closed(
    tmp_path: Path, stage: str, point: str, mid: Any
) -> None:
    halves = await real_halves(tmp_path, stage)
    folder = tmp_path / "run"
    await pause_at(folder, point, halves)
    if mid == "no key":
        mid = halves.saved
    if mid == "another question":
        (asked, _) = (await halves.first({}))["pending_questions"]
        mid = {**halves.saved, "pending_questions": [{**asked, "question_id": "q-9"}]}
    _set_saved(folder, "mid", mid)
    pipeline = open_run(folder, halves)

    text = await submit(pipeline, OTHER)

    assert text.endswith(f" damaged.{_CLOSED}")
    assert halves.used is None and await pipeline.pending_questions() is None


@pytest.mark.parametrize("stage", STAGES)
async def test_a_run_whose_row_has_another_id_finishes_and_is_cleared(
    tmp_path: Path, stage: str
) -> None:
    halves = await real_halves(tmp_path, stage)
    folder = tmp_path / "run"
    await pause_at(folder, "awaiting", halves)
    _change(
        folder,
        "s.db",
        "UPDATE pending_pauses SET pause_json = json_set(pause_json, '$.pause_id', 'other')",
    )
    pipeline = open_run(folder, halves)

    assert " complete. " in await submit(pipeline, OTHER)

    assert await pipeline.pending_questions() is None and halves.used == OTHER


@pytest.mark.parametrize("error", [KeyError("title"), ValueError("No JSON"), TypeError("None")])
async def test_a_failure_of_the_council_itself_does_not_close_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    halves = await real_halves(tmp_path, "gap")
    await pause_at(tmp_path / "run", "awaiting", halves)
    pipeline = open_run(tmp_path / "run", halves)

    async def fails(*_: Any) -> dict[str, Any]:
        raise error

    error.__cause__ = OSError("the cause")
    with monkeypatch.context() as patched:
        patched.setattr(halves, "second", fails)
        assert await submit(pipeline, FIRST) == str(error)
    assert isinstance(error.__cause__, OSError)
    assert await pipeline.pending_questions() is not None

    text, sent = await finish_as_user(pipeline)
    assert "Gap analysis complete" in text and sent == OTHER


async def test_a_step_that_stops_during_a_write_leaves_the_file_usable(tmp_path: Path) -> None:
    halves = await real_halves(tmp_path, "gap")
    await pause_at(tmp_path / "run", "awaiting", halves)
    whole = read_checkpoint(tmp_path / "run")
    whole["channel_versions"]["mid"] = []
    write_checkpoint(tmp_path / "run", whole)
    pipeline = open_run(tmp_path / "run", halves)

    text = await submit(pipeline, OTHER)

    assert text == f"The saved progress of this run is damaged.{_CLOSED}"
    assert await pipeline.pending_questions() is None


async def test_a_valid_run_is_found_behind_a_damaged_row(tmp_path: Path) -> None:
    halves = await real_halves(tmp_path, "gap")
    await pause_at(tmp_path / "run", "awaiting", halves)
    row = ("newer", "2027-01-01", json.dumps({"stage": "gap"}))
    _change(tmp_path / "run", "s.db", "INSERT INTO pending_pauses VALUES (?, ?, ?)", *row)

    text, _ = await finish_as_user(open_run(tmp_path / "run", halves))

    assert "Gap analysis complete" in text


_RUN = {"gap": "gap", "ideation": "idea"}


async def _fails(*_: Any) -> None:
    raise OSError("disk is full")


def _set_clock_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """A process that starts a day before the last checkpoint was written."""
    monkeypatch.setattr(checkpoint_ids, "_last_v6_timestamp", None)
    earlier = SimpleNamespace(time_ns=lambda: time.time_ns() - 86_400 * 10**9)
    monkeypatch.setattr(checkpoint_ids, "time", earlier)


def _set_saved(folder: Path, key: str, value: Any) -> None:
    whole = read_checkpoint(folder)
    whole["channel_values"][key] = value
    write_checkpoint(folder, whole)
