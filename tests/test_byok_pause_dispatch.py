"""BYOK multi-call dispatch stops on pause and never discards a newly created pause."""

from __future__ import annotations

from typing import Any

from _orchestrator_question_fakes import (
    NEED,
    RECORD,
    QuestionPipeline,
    pause_row,
    proposal,
    session_actions,
)

from whitespace.agents.orchestrator_agent import OrchestratorAgent
from whitespace.orchestration._question_types import PausedForQuestions


class _BatchRouter:
    def __init__(self, calls: list[tuple[str, dict[str, Any]]]) -> None:
        self._batches = [calls]
        self.turns = 0

    async def call(self, **_kw: Any) -> dict[str, Any]:
        self.turns += 1
        if not self._batches:
            return {"content": "done", "tool_calls": []}
        batch = self._batches.pop(0)
        return {
            "content": "",
            "tool_calls": [
                {"id": f"c-{i}", "name": name, "arguments": args}
                for i, (name, args) in enumerate(batch)
            ],
        }


class _PausingPipeline(QuestionPipeline):
    def __init__(self) -> None:
        super().__init__()
        self.discard_calls = 0
        self.ideation_outcomes: list[Any] = []

    async def discard_pending_questions(self) -> bool:
        self.discard_calls += 1
        return await super().discard_pending_questions()

    async def analyse_gaps_with_questions(self, *args: Any, **kwargs: Any) -> Any:
        out = await super().analyse_gaps_with_questions(*args, **kwargs)
        if isinstance(out, PausedForQuestions):
            self.pending = pause_row()
        return out

    async def ideate_with_questions(self, *args: Any, **kwargs: Any) -> Any:
        self._record("ideate_with_questions", kwargs)
        out = self.ideation_outcomes.pop(0) if self.ideation_outcomes else []
        if isinstance(out, PausedForQuestions):
            self.pending = pause_row()
        return out


async def test_fresh_start_two_ideation_calls_in_one_turn_stops_on_pause() -> None:
    pipeline = _PausingPipeline()
    pipeline.ideation_outcomes = [PausedForQuestions("ideation", [RECORD]), [proposal("B")]]
    actions = session_actions(
        pipeline,
        ask_questions=True,
        fresh_start=True,
        run_id="job-1",
        gap_run_id="gap-1",
        needs=[NEED],
        user_selected_titles=["Gap A"],
    )
    router = _BatchRouter(
        [
            ("run_ideation", {"selected_titles": ["Gap A"]}),
            ("run_ideation", {"selected_titles": ["Gap A"]}),
        ]
    )

    result = await OrchestratorAgent(router).run("Ideate", actions)  # type: ignore[arg-type]

    assert result.status == "awaiting_answers"
    assert pipeline.pending is not None
    assert pipeline.discard_calls == 0
    assert len(pipeline.calls["ideate_with_questions"]) == 1
    assert router.turns == 1


async def test_fresh_start_discards_preexisting_pause_once_then_preserves_new_pause() -> None:
    pipeline = _PausingPipeline()
    pipeline.pending = pause_row()
    pipeline.ideation_outcomes = [PausedForQuestions("ideation", [RECORD]), [proposal("B")]]
    actions = session_actions(
        pipeline,
        ask_questions=True,
        fresh_start=True,
        run_id="job-2",
        gap_run_id="gap-1",
        needs=[NEED],
        user_selected_titles=["Gap A"],
    )
    router = _BatchRouter(
        [
            ("run_ideation", {"selected_titles": ["Gap A"]}),
            ("run_ideation", {"selected_titles": ["Gap A"]}),
        ]
    )

    result = await OrchestratorAgent(router).run("Ideate", actions)  # type: ignore[arg-type]

    assert result.status == "awaiting_answers"
    assert pipeline.pending is not None
    assert pipeline.discard_calls == 1
    assert len(pipeline.calls["ideate_with_questions"]) == 1


async def test_fresh_start_two_gap_calls_runs_first_half_once_when_paused() -> None:
    pipeline = _PausingPipeline()
    actions = session_actions(pipeline, ask_questions=True, fresh_start=True, run_id="job-1")
    router = _BatchRouter([("run_gap_analysis", {}), ("run_gap_analysis", {})])

    result = await OrchestratorAgent(router).run("Find gaps", actions)  # type: ignore[arg-type]

    assert result.status == "awaiting_answers"
    assert pipeline.pending is not None
    assert pipeline.discard_calls == 0
    assert len(pipeline.calls["analyse_gaps_with_questions"]) == 1
    assert router.turns == 1

    second = await actions.dispatch("run_gap_analysis", {})
    assert "paused" in second.lower() or "waiting" in second.lower()
    assert len(pipeline.calls["analyse_gaps_with_questions"]) == 1
    assert pipeline.pending is not None
