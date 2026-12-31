"""The user's answers to a paused run, and what is saved of them."""

from __future__ import annotations

from whitespace.orchestration._question_types import AnswersDoNotMatch
from whitespace.schemas.question import UserAnswer
from whitespace.store.base import PendingPause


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
