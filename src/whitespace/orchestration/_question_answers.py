"""The user's answers to a paused run, and what is saved of them."""

from __future__ import annotations

from typing import Any

from whitespace.orchestration._question_types import AnswersDoNotMatch
from whitespace.schemas._question_scoring import compute_outcome_score
from whitespace.schemas.question import UserAnswer
from whitespace.store.base import PendingPause, SessionStore


def normalise(pause: PendingPause, submission: list[UserAnswer]) -> list[UserAnswer]:
    """One answer for each asked question: a missing entry or a blank answer is skipped."""
    by_id = {a.question_id: a for a in submission}
    if not any(q.question_id in by_id for q in pause.questions):
        raise AnswersDoNotMatch("the answers name no question of the waiting run")
    normalised: list[UserAnswer] = []
    for question in pause.questions:
        entry = by_id.get(question.question_id)
        if entry is None or entry.status != "answered" or not entry.answer.strip():
            normalised.append(UserAnswer(question_id=question.question_id, status="skipped"))
        else:
            normalised.append(entry)
    return normalised


def progress_fits_row(pause: PendingPause, asked: list[str], used: list[UserAnswer]) -> bool:
    """Whether a run's saved progress has the questions of its row, and only answers that the
    form can send again and that the row has too."""
    if asked != [question.question_id for question in pause.questions]:
        return False
    if not used:
        return True
    sent = _sent_answers(pause)
    return used == normalise(pause, used) and (sent is None or used == sent)


def _sent_answers(pause: PendingPause) -> list[UserAnswer] | None:
    """The answers that the row says were sent last; ``None`` when it does not have them."""
    if any(question.status not in ("answered", "skipped") for question in pause.questions):
        return None
    fields = {"question_id", "status", "answer"}
    return [UserAnswer.model_validate(q.model_dump(include=fields)) for q in pause.questions]


def names_its_run(pause: PendingPause, runs: list[tuple[Any, Any]]) -> bool:
    """Whether every saved part of a run is of the run and the gap run that its row names.

    A row that does not know its gap run needs the parts to agree on it."""
    gap_run_id = pause.gap_run_id if pause.gap_run_id is not None else runs[0][1]
    return all(named == (pause.thread_id, gap_run_id) for named in runs)


async def write_answers(store: SessionStore, answers: list[UserAnswer]) -> None:
    current = {r.question_id: r for r in await store.list_question_records()}
    for answer in answers:
        record = current.get(answer.question_id)
        if record is None:
            continue
        updated = record.model_copy(update={"status": answer.status, "answer": answer.answer})
        await store.update_question_record(
            answer.question_id,
            status=answer.status,
            answer=answer.answer,
            outcome_score=compute_outcome_score(updated),
        )


def with_answers(pause: PendingPause, sent: list[UserAnswer], *, computed: bool) -> PendingPause:
    """The row of a run that computes, or did compute, its result with ``sent``. It keeps them,
    so that the form can show them also when a question's own record is lost."""
    by_id = {answer.question_id: answer for answer in sent}
    questions = [
        question.model_copy(
            update={
                "status": by_id[question.question_id].status,
                "answer": by_id[question.question_id].answer,
            }
        )
        for question in pause.questions
    ]
    return pause.model_copy(update={"computed": computed, "questions": questions})


async def expire_open(store: SessionStore, pause: PendingPause) -> None:
    """Expire the questions of a run that ends; one that was answered or skipped stays so."""
    asked = {question.question_id for question in pause.questions}
    for record in await store.list_question_records():
        if record.question_id in asked and record.status == "pending":
            await store.update_question_record(
                record.question_id, status="expired", outcome_score=0.0
            )
