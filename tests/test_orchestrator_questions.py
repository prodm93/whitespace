"""The orchestrator with questions: submitting answers, their refusals, status."""

from __future__ import annotations

from typing import Any

import pytest
from _orchestrator_question_fakes import (
    ANSWERS,
    NEED,
    NO_SUBMISSION,
    RECORD,
    STRING_15,
    STRING_16,
    STRING_19,
    QuestionPipeline,
    ScriptedRouter,
    session_actions,
)

from whitespace.agents._tool_loop import TerminalToolError
from whitespace.agents.orchestrator_agent import OrchestratorAgent
from whitespace.orchestration._question_types import (
    AnswersDoNotMatch,
    AnswersLocked,
    NoPendingPause,
    QuestionRunBusy,
)


async def test_a_submission_continues_the_run_and_fills_the_needs() -> None:
    pipeline = QuestionPipeline()
    actions = session_actions(pipeline, question_answers=ANSWERS, pending_questions=[RECORD])

    result = await actions.dispatch("submit_question_answers", {})

    assert result == "Gap analysis complete. 1 gaps found: Gap A"
    assert actions.session.needs == [NEED]
    assert actions.session.pending_questions == []


@pytest.mark.parametrize("answers", [None, []])
async def test_no_submission_returns_the_fixed_text_and_changes_nothing(answers: Any) -> None:
    pipeline = QuestionPipeline()
    actions = session_actions(pipeline, question_answers=answers)

    assert await actions.dispatch("submit_question_answers", {}) == NO_SUBMISSION
    assert pipeline.resume_calls == 0


async def test_a_submission_is_used_once_per_job() -> None:
    pipeline = QuestionPipeline()
    actions = session_actions(pipeline, question_answers=ANSWERS)

    await actions.dispatch("submit_question_answers", {})
    second = await actions.dispatch("submit_question_answers", {})

    assert second == NO_SUBMISSION
    assert pipeline.resume_calls == 1


@pytest.mark.parametrize(
    "error,reason",
    [
        (NoPendingPause(), STRING_16),
        (AnswersDoNotMatch(), STRING_16),
        (QuestionRunBusy(), STRING_15),
        (AnswersLocked(), STRING_19),
    ],
)
async def test_each_refusal_of_a_submission_shows_its_string(error: Exception, reason: str) -> None:
    pipeline = QuestionPipeline()
    pipeline.resume_result = error
    actions = session_actions(pipeline, question_answers=ANSWERS)

    assert await actions.dispatch("submit_question_answers", {}) == reason
    assert actions.session.blocked_reason == reason


async def test_a_failed_continue_fails_the_job_and_stops_the_tools() -> None:
    pipeline = QuestionPipeline()
    pipeline.resume_result = RuntimeError("second half failed")
    actions = session_actions(pipeline, question_answers=ANSWERS)
    agent = OrchestratorAgent(ScriptedRouter(["submit_question_answers", "get_status"]))  # type: ignore[arg-type]

    with pytest.raises(TerminalToolError, match="second half failed"):
        await agent.run("Continue the analysis with my answers.", actions)

    assert pipeline.resume_calls == 1


async def test_status_shows_waiting_questions_and_ready_answers() -> None:
    actions = session_actions(
        QuestionPipeline(), pending_questions=[RECORD], question_answers=ANSWERS
    )
    empty = session_actions(QuestionPipeline())

    status = await actions.dispatch("get_status", {})
    status_empty = await empty.dispatch("get_status", {})

    assert "questions waiting for the user: 1" in status
    assert "answers ready to submit: 1" in status
    assert "answers ready to submit: 0" in status_empty
