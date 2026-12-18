"""The orchestrator starting question runs: pauses, refusals, fresh starts, run identity."""

from __future__ import annotations

from typing import Any

import pytest
from _orchestrator_question_fakes import (
    NEED,
    RECORD,
    STRING_17,
    STRING_18,
    QuestionPipeline,
    ScriptedRouter,
    pause_row,
    proposal,
    session_actions,
)

from whitespace.agents._orchestrator_actions import OrchestratorActions
from whitespace.agents.orchestrator_agent import OrchestratorAgent
from whitespace.orchestration._question_types import (
    PauseAlreadyPending,
    QuestionRunBusy,
)


async def test_a_paused_gap_run_ends_the_job_awaiting_answers() -> None:
    actions = session_actions(QuestionPipeline(), ask_questions=True, run_id="job-1")
    agent = OrchestratorAgent(ScriptedRouter(["run_gap_analysis"]))  # type: ignore[arg-type]

    result = await agent.run("Find gaps", actions)

    assert result.status == "awaiting_answers"
    assert result.questions == [RECORD]
    assert result.stage == "gap"


async def test_a_selection_while_a_pause_is_pending_does_not_continue_it() -> None:
    pipeline = QuestionPipeline()
    pipeline.pending = pause_row()
    actions = session_actions(pipeline, user_selected_titles=["Gap A"], needs=[NEED])

    result = await actions.dispatch("run_ideation", {"selected_titles": ["Gap A"]})

    assert result == STRING_17
    assert pipeline.resume_calls == 0
    assert "ideate" not in pipeline.calls


async def test_a_new_run_while_a_pause_is_pending_is_refused() -> None:
    pipeline = QuestionPipeline()
    pipeline.pending = pause_row()

    result = await session_actions(pipeline).dispatch("run_gap_analysis", {})

    assert result == STRING_17
    assert pipeline.calls == {}


@pytest.mark.parametrize(
    "error,reason", [(PauseAlreadyPending(), STRING_17), (QuestionRunBusy(), STRING_18)]
)
async def test_a_refused_question_run_shows_its_string(error: Exception, reason: str) -> None:
    pipeline = QuestionPipeline()
    pipeline.gap_result = error
    actions = session_actions(pipeline, ask_questions=True)

    assert await actions.dispatch("run_gap_analysis", {}) == reason
    assert actions.session.blocked_reason == reason


async def test_a_fresh_start_while_another_run_works_is_refused() -> None:
    pipeline = QuestionPipeline()
    pipeline.pending = pause_row()
    pipeline.discard_result = QuestionRunBusy()

    result = await session_actions(pipeline, fresh_start=True).dispatch("run_gap_analysis", {})

    assert result == STRING_18


async def test_a_fresh_start_discards_the_pause_and_runs() -> None:
    pipeline = QuestionPipeline()
    pipeline.pending = pause_row()

    await session_actions(pipeline, fresh_start=True).dispatch("run_gap_analysis", {})

    assert pipeline.pending is None
    assert len(pipeline.calls["analyse_gaps"]) == 1


async def test_questions_on_sends_the_job_id_to_both_question_runs() -> None:
    pipeline = QuestionPipeline()
    pipeline.gap_result = [NEED]
    gap = session_actions(pipeline, ask_questions=True, run_id="job-1")
    idea = session_actions(
        pipeline,
        ask_questions=True,
        run_id="job-1",
        gap_run_id="gap-1",
        needs=[NEED],
        user_selected_titles=["Gap A"],
    )

    await gap.dispatch("run_gap_analysis", {})
    await idea.dispatch("run_ideation", {"selected_titles": ["Gap A"]})

    assert pipeline.calls["analyse_gaps_with_questions"][0]["run_id"] == "job-1"
    sent = pipeline.calls["ideate_with_questions"][0]
    assert (sent["run_id"], sent["gap_run_id"], sent["domain"]) == (
        "job-1-ideation-1",
        "gap-1",
        "energy",
    )
    assert sent["job_id"] == "job-1"
    assert "ideate" not in pipeline.calls


async def test_questions_off_calls_ideate_with_the_job() -> None:
    pipeline = QuestionPipeline()
    actions = session_actions(
        pipeline, run_id="job-1", gap_run_id="gap-1", needs=[NEED], user_selected_titles=["Gap A"]
    )

    await actions.dispatch("run_ideation", {"selected_titles": ["Gap A"]})

    assert pipeline.calls["ideate"] == [
        {"gap_run_id": "gap-1", "fresh_start": False, "job_id": "job-1"}
    ]
    assert "ideate_with_questions" not in pipeline.calls


def _ideation_job(pipeline: QuestionPipeline, **session: Any) -> OrchestratorActions:
    return session_actions(
        pipeline,
        run_id="job-1",
        gap_run_id="gap-1",
        needs=[NEED],
        user_selected_titles=["Gap A"],
        **session,
    )


@pytest.mark.parametrize("ask_questions", [False, True])
async def test_each_ideation_call_adds_its_proposals_to_the_job(ask_questions: bool) -> None:
    pipeline = QuestionPipeline()
    pipeline.ideas = [[proposal("A")], [proposal("B")], []]
    actions = _ideation_job(pipeline, ask_questions=ask_questions)

    for _ in range(3):
        await actions.dispatch("run_ideation", {"selected_titles": ["Gap A"]})

    assert [p.title for p in actions.session.proposals] == ["A", "B"]


async def test_each_question_ideation_call_runs_under_its_own_run_id() -> None:
    pipeline = QuestionPipeline()
    actions = _ideation_job(pipeline, ask_questions=True)

    await actions.dispatch("run_ideation", {"selected_titles": ["Gap A"]})
    await actions.dispatch("run_ideation", {"selected_titles": ["Gap A"]})

    sent = pipeline.calls["ideate_with_questions"]
    assert [s["run_id"] for s in sent] == ["job-1-ideation-1", "job-1-ideation-2"]
    assert [s["job_id"] for s in sent] == ["job-1", "job-1"]
