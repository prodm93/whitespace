"""Pause shell: runs, continues and reads a run that is saved in a checkpoint file."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.errors import EmptyChannelError, EmptyInputError, InvalidUpdateError
from langgraph.types import Command

from whitespace.error_report import error_place
from whitespace.orchestration._council_halves import CouncilHalves
from whitespace.orchestration._question_graph import CouncilFailed, build_graph
from whitespace.orchestration._question_types import NoPendingPause
from whitespace.retrieval_errors import CheckpointIntegrityError
from whitespace.schemas.question import UserAnswer

logger = logging.getLogger(__name__)

_DAMAGED_FILE = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
# What LangGraph and the parsers raise for saved data that does not fit together.
_UNREADABLE = (
    InvalidUpdateError,
    EmptyChannelError,
    EmptyInputError,
    LookupError,
    NotImplementedError,
    AttributeError,
    TypeError,
    ValueError,
)

ThreadStatus = Literal["awaiting", "second_half_pending", "complete", "missing"]


@dataclass
class PauseOutcome:
    questions: list[dict[str, Any]] = field(default_factory=list)
    result: dict[str, Any] | None = None


@dataclass(frozen=True)
class Progress:
    """How far a run got, which questions it asked, and the answers that it finished with.

    ``runs`` has the run and the gap run that each saved part of it names."""

    status: ThreadStatus
    asked: list[str] = field(default_factory=list)
    used: list[UserAnswer] = field(default_factory=list)
    runs: list[tuple[Any, Any]] = field(default_factory=list)


@contextmanager
def _reading(path: str) -> Iterator[None]:
    """Raise ``CheckpointIntegrityError`` for data that cannot be read.

    Any other failure of the file, such as a lock, is raised unchanged: it can pass.
    """
    try:
        yield
    except sqlite3.DatabaseError as error:
        if getattr(error, "sqlite_errorcode", 0) & 0xFF not in _DAMAGED_FILE:
            raise
        raise CheckpointIntegrityError(
            f"The file of paused runs, {path}, is damaged. Move it to another place."
        ) from None
    except _UNREADABLE as error:
        logger.error("The progress of a paused run cannot be read: %s", error_place(error))
        raise CheckpointIntegrityError("The saved progress of this run is damaged.") from None


def _config(thread_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread_id}}


async def _last_step(graph: Any, config: dict[str, Any]) -> Any:
    """The step that has the result, or else the newest one.

    LangGraph orders the steps by their time, so after a change of the clock the step with the
    result can be behind an older one.
    """
    newest = await graph.aget_state(config)
    if not newest.values or "result" in newest.values:
        return newest
    async for step in graph.aget_state_history(config):
        if "result" in step.values:
            return step
    return newest


class QuestionPauseShell:
    """Runs a council's halves around one interrupt, with every step in a checkpoint file.

    The ask step only calls ``interrupt``, because a continue runs that node
    again from its top. A second half that failed is retried from the end of
    the ask step, with no input; ``Command(resume=...)`` is only for a run
    with an open question.
    """

    def __init__(self, checkpoint_path: str) -> None:
        self._path = checkpoint_path

    @asynccontextmanager
    async def _graph(
        self, halves: CouncilHalves, sent: list[dict[str, Any]] | None = None
    ) -> AsyncIterator[Any]:
        Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        async with AsyncSqliteSaver.from_conn_string(self._path) as saver:
            with _reading(self._path):
                await saver.setup()
            try:
                yield build_graph(halves, saver, sent or [])
            finally:
                # A checkpoint write may still be committing after a failed resume.
                async with saver.lock:
                    await saver.conn.rollback()

    async def run(
        self, thread_id: str, halves: CouncilHalves, initial: dict[str, Any]
    ) -> PauseOutcome:
        async with self._graph(halves) as graph:
            return await self._advance(graph, {"mid": initial}, thread_id)

    async def progress(self, thread_id: str, halves: CouncilHalves) -> Progress:
        async with self._graph(halves) as graph:
            return await self._progress(graph, thread_id)

    async def resume(
        self, thread_id: str, halves: CouncilHalves, answers: list[dict[str, Any]]
    ) -> PauseOutcome:
        config = _config(thread_id)
        async with self._graph(halves, answers) as graph:
            status = (await self._progress(graph, thread_id)).status
            if status == "missing":
                raise NoPendingPause(f"no paused run for thread {thread_id}")
            if status == "complete":
                with _reading(self._path):
                    snapshot = await _last_step(graph, config)
                return PauseOutcome(result=snapshot.values["result"])
            if status == "awaiting":
                return await self._advance(graph, Command(resume=True), thread_id)
            with _reading(self._path):
                await graph.aupdate_state(config, {}, as_node="ask_user")
            return await self._advance(graph, None, thread_id)

    async def discard(self, thread_id: str) -> None:
        Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        async with AsyncSqliteSaver.from_conn_string(self._path) as saver:
            with _reading(self._path):
                await saver.adelete_thread(thread_id)

    async def _progress(self, graph: Any, thread_id: str) -> Progress:
        """Read how far the run got. Once its first half is saved, its second half can always run,
        also when a write that failed left no question and no next step."""
        with _reading(self._path):
            snapshot = await _last_step(graph, _config(thread_id))
            values = snapshot.values
            if not values:
                return Progress("missing")
            parts = [values["mid"], *([values["result"]] if "result" in values else [])]
            runs = [(part.get("run_id"), part.get("gap_run_id")) for part in parts]
            if "result" in values:
                used = [UserAnswer.model_validate(a) for a in values.get("answers", [])]
                return Progress("complete", [a.question_id for a in used], used, runs)
            if snapshot.next == ("first_half",):
                logger.error("Thread %s stopped before its first half was saved", thread_id)
                raise CheckpointIntegrityError("The saved progress of this run is incomplete.")
            questions = values["mid"]["pending_questions"]
            asked = [question["question_id"] for question in questions]
        status: ThreadStatus = "awaiting" if snapshot.interrupts else "second_half_pending"
        return Progress(status, asked, runs=runs)

    async def _advance(self, graph: Any, given: Any, thread_id: str) -> PauseOutcome:
        """Run the graph to its next stop. A failure of the council is raised unchanged."""
        try:
            with _reading(self._path):
                out = await graph.ainvoke(given, _config(thread_id))
        except CouncilFailed as failed:
            raise failed.error from failed.error.__cause__
        if "__interrupt__" in out:
            return PauseOutcome(questions=list(out["__interrupt__"][0].value))
        return PauseOutcome(result=out.get("result"))
