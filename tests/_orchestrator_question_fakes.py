"""Fakes for orchestrator tests with questions: a recording pipeline, a scripted router."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from whitespace.agents._orchestrator_actions import OrchestratorActions
from whitespace.agents._orchestrator_session import AnalysisSession
from whitespace.orchestration._question_types import PausedForQuestions, ResumedRun
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.idea import IdeationProposal
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.schemas.question import QuestionRecord, UserAnswer
from whitespace.store.base import PendingPause

STRING_15 = "These questions already have answers. The analysis continues."
STRING_16 = "No questions are waiting for an answer."
STRING_17 = "A run is waiting for your answers. Answer or skip the questions first."
STRING_18 = "Another run is in progress. Wait for it to finish, then try again."
STRING_19 = "The analysis already finished with your earlier answers. Reload the page to continue."
NO_SUBMISSION = "No answers were submitted by the user. Stop and report."

RECORD = QuestionRecord(
    question_id="q-1",
    run_id="job-1",
    stage="gap",
    purpose="clarify",
    question="Which packs?",
    hypothesis="h",
    rationale="r",
    asker_role="gap_identifier_1",
    asked=True,
    created_at=datetime(2026, 11, 11, tzinfo=UTC),
)
NEED = UnmetNeed(title="Gap A", description="d", current_state="c", why_unmet="w")
ANSWERS = [UserAnswer(question_id="q-1", status="answered", answer="Pouch cells")]


class QuestionPipeline:
    def __init__(self) -> None:
        self.pending: PendingPause | None = None
        self.resume_result: ResumedRun | Exception = ResumedRun("gap", needs=[NEED])
        self.resume_calls = 0
        self.gap_result: Any = PausedForQuestions("gap", [RECORD])
        self.calls: dict[str, list[dict[str, Any]]] = {}
        self.discard_result: bool | Exception = True
        self.ideas: list[list[IdeationProposal]] = []

    def _record(self, name: str, kwargs: dict[str, Any]) -> None:
        self.calls.setdefault(name, []).append(kwargs)

    async def pending_questions(self) -> PendingPause | None:
        return self.pending

    async def discard_pending_questions(self) -> bool:
        if isinstance(self.discard_result, Exception):
            raise self.discard_result
        self.pending = None
        return self.discard_result

    async def resume_questions(self, submission: list[UserAnswer]) -> ResumedRun:
        self.resume_calls += 1
        if isinstance(self.resume_result, Exception):
            raise self.resume_result
        return self.resume_result

    async def analyse_gaps(self, *args: Any, **kwargs: Any) -> list[UnmetNeed]:
        self._record("analyse_gaps", kwargs)
        return [NEED]

    async def analyse_gaps_with_questions(self, *args: Any, **kwargs: Any) -> Any:
        self._record("analyse_gaps_with_questions", kwargs)
        if isinstance(self.gap_result, Exception):
            raise self.gap_result
        return self.gap_result

    async def ideate(self, *args: Any, **kwargs: Any) -> list[Any]:
        self._record("ideate", kwargs)
        return self.ideas.pop(0) if self.ideas else []

    async def ideate_with_questions(self, *args: Any, **kwargs: Any) -> list[Any]:
        self._record("ideate_with_questions", kwargs)
        return self.ideas.pop(0) if self.ideas else []


def pause_row() -> PendingPause:
    return PendingPause(
        pause_id="p",
        job_id="job-0",
        thread_id="job-0",
        stage="gap",
        questions=[RECORD],
        created_at=datetime(2026, 11, 11, tzinfo=UTC),
    )


def session_actions(pipeline: QuestionPipeline, **session: Any) -> OrchestratorActions:
    defaults: dict[str, Any] = {"profile": ProfessionalProfile(), "domain": "energy"}
    return OrchestratorActions(pipeline, AnalysisSession(**{**defaults, **session}))  # type: ignore[arg-type]


class ScriptedRouter:
    def __init__(self, names: list[str]) -> None:
        self.replies = [
            {"content": "", "tool_calls": [{"id": str(i), "name": n, "arguments": {}}]}
            for i, n in enumerate(names)
        ] + [{"content": "done", "tool_calls": []}]

    async def call(self, **_kw: Any) -> dict[str, Any]:
        return self.replies.pop(0)


def proposal(title: str) -> IdeationProposal:
    return IdeationProposal(
        title=title,
        problem_statement="p",
        technical_approach="t",
        why_this_person="y",
        differentiation_from_prior_art="d",
        limitations="l",
    )
