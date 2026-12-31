"""A paused run at each point where it can wait, every way to damage what it saved, and a user."""

from __future__ import annotations

import json
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from _gap_council_runs import initial_state, kill_x_then, real_council
from _ideation_council_helpers import ideation
from _question_runs_helpers import QuestionsOnlyPipeline, make_record
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from whitespace.agents._orchestrator_question_actions import submit_answers
from whitespace.agents._orchestrator_session import AnalysisSession
from whitespace.agents._tool_loop import TerminalToolError
from whitespace.orchestration._council_halves import GapHalves, IdeationHalves
from whitespace.orchestration._gap_council_state import dump_mid_state
from whitespace.orchestration._ideation_council_state import dump_ideation_state
from whitespace.orchestration._question_pause import QuestionPauseShell
from whitespace.orchestration._question_runs import QuestionRuns
from whitespace.orchestration._question_types import PendingView, pending_view
from whitespace.schemas.question import UserAnswer
from whitespace.store.sqlite_store import SqliteSessionStore

STAGES = ("gap", "ideation")
# The run waits for a first answer; its second half failed; its result was not saved;
# or the process also ended before the run was marked as finished.
POINTS = ("awaiting", "failed", "finished", "finished unmarked")
FIRST = {"q-1": "Below 90 C", "q-2": ""}
OTHER = {"q-1": "Above 90 C", "q-2": "Aluminium"}

Damage = Callable[[Path], None]
_WRONG: tuple[Any, ...] = (None, 7, "other", [], [7], {}, {"other": 7})
_serde = JsonPlusSerializer()


class Halves:
    """A real council that starts from a saved first half; ``used`` led to the last result."""

    def __init__(self, real: Any, saved: dict[str, Any], *, fails: bool = False) -> None:
        self.stage, self.real, self.saved, self.fails = real.stage, real, saved, fails
        self.used: dict[str, str] | None = None

    async def first(self, _state: dict[str, Any]) -> dict[str, Any]:
        asked = [make_record(key).model_dump(mode="json") for key in FIRST]
        return {**self.saved, "pending_questions": asked}

    async def second(self, state: dict[str, Any], answers: list[dict[str, Any]]) -> dict[str, Any]:
        if self.fails:
            raise RuntimeError("The model provider failed")
        result: dict[str, Any] = await self.real.second(state, answers)
        self.used = {a["question_id"]: a["answer"] for a in answers}
        return result


class _FullDisk(SqliteSessionStore):
    """Cannot save a result, nor the finished mark when ``unmarked`` is set."""

    unmarked = False

    async def save_gap_run(self, run: Any) -> None:
        raise OSError("disk is full")

    async def save_idea_run(self, run: Any) -> None:
        raise OSError("disk is full")

    async def save_pending_pause(self, pause: Any) -> None:
        if self.unmarked and pause.computed:
            raise OSError("disk is full")
        await super().save_pending_pause(pause)


def open_run(
    folder: Path, halves: Halves, store: SqliteSessionStore | None = None
) -> QuestionsOnlyPipeline:
    store = store or SqliteSessionStore(folder / "s.db")
    shell = QuestionPauseShell(str(folder / "checkpoints.db"))
    return QuestionsOnlyPipeline(QuestionRuns(store, shell, halves, halves), store)  # type: ignore[arg-type]


async def real_halves(folder: Path, stage: str) -> Halves:
    store = SqliteSessionStore(folder / "council.db")
    if stage == "gap":
        council, _, _ = real_council(store, kill_x_then(keep_after=False))
        saved = dump_mid_state(await council.run_first_half(initial_state()))
        return Halves(GapHalves(council), json.loads(json.dumps({**saved, "run_id": "job-1"})))
    run = ideation()
    saved = dump_ideation_state(await run.first(negatives="Old ideas"))
    saved |= {"run_id": "job-1", "gap_run_id": "gap-7"}
    return Halves(IdeationHalves(run.council), json.loads(json.dumps(saved)))


async def submit(pipeline: QuestionsOnlyPipeline, answers: dict[str, str]) -> str:
    """What the user reads after sending the form; a blank field is a skipped question."""
    sent = [
        UserAnswer(question_id=key, status="answered" if text else "skipped", answer=text)
        for key, text in answers.items()
    ]
    try:
        return await submit_answers(pipeline, AnalysisSession(question_answers=sent))  # type: ignore[arg-type]
    except TerminalToolError as stopped:
        return str(stopped)


async def pause_at(folder: Path, point: str, halves: Halves) -> None:
    """Leave a run in ``folder`` that waits at ``point`` with ``FIRST`` as its answers so far."""
    folder.mkdir(parents=True)
    pipeline = open_run(folder, halves)
    assert pipeline._store is not None and pipeline._question_runs is not None
    await pipeline._store.save_question_records([make_record(key) for key in FIRST])
    first = {key: halves.saved[key] for key in ("run_id", "gap_run_id") if key in halves.saved}
    await pipeline._question_runs.start(halves.stage, "job-1", first)
    if point == "awaiting":
        return
    if point == "failed":
        halves.fails = True
        assert "provider failed" in await submit(pipeline, FIRST)
        halves.fails = False
        return
    full = _FullDisk(folder / "s.db")
    full.unmarked = point == "finished unmarked"
    assert "disk is full" in await submit(open_run(folder, halves, full), FIRST)


def shown(view: PendingView) -> dict[str, str]:
    """The text that the form shows for each question."""
    return {q.question_id: q.answer if q.status == "answered" else "" for q in view.questions}


async def finish_as_user(pipeline: QuestionsOnlyPipeline) -> tuple[str, dict[str, str]]:
    """Answer until no question waits; give the last message and the answers sent for it.

    A form that can be edited gets new answers; a locked one is sent as it is shown.
    """
    assert pipeline._store is not None
    text, sent = "", {}
    for _ in range(3):
        view = await pending_view(pipeline._store)
        if view is None:
            return text, sent
        assert view.questions, "the form is empty"
        texts = list(OTHER.values())
        new = {q.question_id: texts[n % 2] for n, q in enumerate(view.questions)}
        sent = new if view.editable else shown(view)
        text = await submit(pipeline, sent)
    assert await pending_view(pipeline._store) is None, f"still waiting after: {text}"
    return text, sent


def _sql(folder: Path, name: str, statement: str, *values: Any) -> None:
    with sqlite3.connect(folder / name) as db:
        db.execute(statement, values)
    db.close()


def _row(folder: Path, name: str, query: str) -> tuple[Any, ...]:
    with sqlite3.connect(folder / name) as db:
        row = db.execute(query).fetchone()
    db.close()
    return tuple(row)


def _lose(holder: dict[str, Any], key: str) -> None:
    del holder[key]


def _put(wrong: Any) -> Callable[[dict[str, Any], str], None]:
    return lambda holder, key: holder.update({key: wrong})


def _changed(
    value: Any, turn: int | None
) -> Iterator[tuple[str, Callable[[dict[str, Any], str], None]]]:
    """Lose a value, or put one of another type or content in its place; all, or the one whose
    ``turn`` it is."""
    ways = [("lost", _lose)] + [(f"= {w}", _put(w)) for w in _WRONG if w != value]
    yield from ways if turn is None else [ways[turn % len(ways)]]


_LATEST = "(SELECT max(checkpoint_id) FROM checkpoints)"


def read_checkpoint(folder: Path) -> dict[str, Any]:
    kind, data = _row(
        folder,
        "checkpoints.db",
        f"SELECT type, checkpoint FROM checkpoints WHERE checkpoint_id = {_LATEST}",
    )
    loaded: dict[str, Any] = _serde.loads_typed((kind, data))
    return loaded


def write_checkpoint(folder: Path, changed: dict[str, Any]) -> None:
    kind, data = _serde.dumps_typed(changed)
    statement = f"UPDATE checkpoints SET type = ?, checkpoint = ? WHERE checkpoint_id = {_LATEST}"
    _sql(folder, "checkpoints.db", statement, kind, data)


def _in_checkpoint(path: tuple[Any, ...], change: Callable[[dict[str, Any], str], None]) -> Damage:
    def damage(folder: Path) -> None:
        whole = read_checkpoint(folder)
        holder = whole
        for key in path[:-1]:
            holder = holder[key]
        change(holder, path[-1])
        write_checkpoint(folder, whole)

    return damage


def checkpoint_damage(folder: Path, turn: int | None = None) -> Iterator[tuple[str, Damage]]:
    """Each value that LangGraph saved for the last step, and each value of the run in it."""
    whole = read_checkpoint(folder)
    paths: list[tuple[Any, ...]] = [(key,) for key in whole]
    paths += [("channel_values", key) for key in whole["channel_values"]]
    paths += [("channel_versions", key) for key in whole["channel_versions"]]
    if "mid" in whole["channel_values"]:
        paths += [("channel_values", "mid", "pending_questions")]
    for number, _ in enumerate(whole["channel_values"].get("answers", [])):
        paths += [("channel_values", "answers", number, key) for key in ("question_id", "status")]
    for place, path in enumerate(paths):
        value: Any = whole
        for key in path:
            value = value[key]
        for name, change in _changed(value, None if turn is None else turn + place):
            yield f"checkpoint {'.'.join(map(str, path))} {name}", _in_checkpoint(path, change)
    columns = {"type": "other", "metadata": b"null", "checkpoint": b"\xc1", "thread_id": "other"}
    for column, wrong in columns.items():

        def damage(folder: Path, column: str = column, wrong: Any = wrong) -> None:
            _sql(folder, "checkpoints.db", f"UPDATE checkpoints SET {column} = ?", wrong)

        yield f"checkpoint column {column}", damage
    for column, wrong in {"value": b"\xc1", "channel": "other", "type": "other"}.items():

        def spoil(folder: Path, column: str = column, wrong: Any = wrong) -> None:
            _sql(folder, "checkpoints.db", f"UPDATE writes SET {column} = ?", wrong)

        yield f"write column {column}", spoil

    def double(folder: Path) -> None:
        keys = "thread_id, checkpoint_ns, checkpoint_id, task_id"
        for idx in (50, 51):
            rows = f"SELECT DISTINCT {keys}, {idx}, 'answers', 'null', x'' FROM writes"
            into = f"writes ({keys}, idx, channel, type, value)"
            _sql(folder, "checkpoints.db", f"INSERT INTO {into} {rows}")

    yield "write doubled", double
    for table in ("writes", "checkpoints"):

        def empty(folder: Path, table: str = table) -> None:
            _sql(folder, "checkpoints.db", f"DELETE FROM {table}")

        yield f"{table} lost", empty


def _json_damage(
    table: str, key: str, column: str, folder: Path, turn: int | None
) -> Iterator[tuple[str, Damage]]:
    """Each value inside the first row's JSON, the JSON as a whole, and the row's own key."""
    row = f"rowid = (SELECT min(rowid) FROM {table})"
    saved = json.loads(_row(folder, "s.db", f"SELECT {column} FROM {table} WHERE {row}")[0])

    def write(name: str, value: Any, cast: str = "?") -> Damage:
        return lambda at: _sql(at, "s.db", f"UPDATE {table} SET {name} = {cast} WHERE {row}", value)

    for place, (field, value) in enumerate(saved.items()):
        for name, change in _changed(value, None if turn is None else turn + place):
            changed = dict(saved)
            change(changed, field)
            yield f"{table}.{field} {name}", write(column, json.dumps(changed))
    for wrong in ("", "null", "[]", "{}", '{"cut": ', b"\xff"):
        yield f"{table} is {wrong!r}", write(column, wrong)
    yield f"{table} is not UTF-8", write(column, b"\xff\xfe", "CAST(? AS TEXT)")
    for wrong in ("other", None, b"other", 7):
        yield f"{table} key {wrong!r}", write(key, wrong)
    yield f"{table} key not UTF-8", write(key, b"\xff\xfe", "CAST(? AS TEXT)")
    yield f"{table} date", write("created_at", "other")
    yield f"{table} row lost", lambda at: _sql(at, "s.db", f"DELETE FROM {table} WHERE {row}")


def store_damage(folder: Path, turn: int | None = None) -> Iterator[tuple[str, Damage]]:
    """Each value of the waiting run's row and of its first question's record."""
    yield from _json_damage("pending_pauses", "pause_id", "pause_json", folder, turn)
    yield from _json_damage("questions", "question_id", "record_json", folder, turn)


def damaged_copy(saved: Path, target: Path, damage: Damage) -> Path:
    shutil.copytree(saved, target)
    damage(target)
    return target
