"""BYOK restores earlier proposals of the same job when a paused ideation call finishes."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pytest
from _ideation_evidence_helpers import graph_context
from _question_runs_helpers import FakeGapHalves, make_record

from whitespace.agents._ideation_evidence import PreparedIdeation
from whitespace.api import handlers
from whitespace.api.state import AppState
from whitespace.orchestration._pipeline_questions import PipelineQuestionsMixin
from whitespace.orchestration._question_pause import QuestionPauseShell
from whitespace.orchestration._question_runs import QuestionRuns
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.idea import IdeationProposal
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.store.base import GapRun
from whitespace.store.sqlite_store import SqliteSessionStore

_NEED = UnmetNeed(title="Gap A", description="d", current_state="c", why_unmet="w")
_PROFILE = ProfessionalProfile(hard_skills=["Python"], domain_knowledge=["energy"])


def _proposal(title: str) -> IdeationProposal:
    return IdeationProposal(
        title=title,
        problem_statement="p",
        technical_approach="t",
        why_this_person="y",
        differentiation_from_prior_art="d",
        limitations="l",
    )


class _ScriptedIdeaHalves:
    stage: Literal["gap", "ideation"] = "ideation"

    def __init__(self, steps: list[tuple[bool, list[IdeationProposal]]]) -> None:
        self._steps = list(steps)
        self._outputs: dict[str, list[IdeationProposal]] = {}

    async def first(self, state: dict[str, Any]) -> dict[str, Any]:
        asks, proposals = self._steps.pop(0)
        self._outputs[state["run_id"]] = proposals
        pending = (
            [make_record("q-1").model_copy(update={"stage": "ideation"}).model_dump(mode="json")]
            if asks
            else []
        )
        return {**state, "pending_questions": pending}

    async def second(self, state: dict[str, Any], answers: list[dict[str, Any]]) -> dict[str, Any]:
        proposals = self._outputs[state["run_id"]]
        return {
            "run_id": state["run_id"],
            "gap_run_id": state["gap_run_id"],
            "selected_need_titles": ["Gap A"],
            "proposals": [p.model_dump(mode="json") for p in proposals],
            "discards": [],
        }


class _ScriptedRouter:
    def __init__(self, turns: list[list[tuple[str, dict[str, Any]]]]) -> None:
        self._turns = list(turns)

    async def call(self, **_kw: Any) -> dict[str, Any]:
        if not self._turns:
            return {"content": "done", "tool_calls": []}
        calls = [
            {"id": f"c-{i}", "name": name, "arguments": args}
            for i, (name, args) in enumerate(self._turns.pop(0))
        ]
        return {"content": "", "tool_calls": calls}


class _FakePipeline(PipelineQuestionsMixin):
    def __init__(self, store: SqliteSessionStore, runs: QuestionRuns, router: Any) -> None:
        self._store = store
        self._dedup = None  # type: ignore[assignment]
        self._question_runs = runs
        self.router = router

    async def _ideation_context(self, *args: Any, **kwargs: Any) -> PreparedIdeation:
        return await graph_context(*args, **kwargs)


async def _run_two_call_scenario(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    second_proposals: list[IdeationProposal],
) -> tuple[dict[str, Any], SqliteSessionStore]:
    store = SqliteSessionStore(tmp_path / "s.db")
    await store.save_gap_run(
        GapRun(
            run_id="gap-1",
            timestamp=datetime(2026, 12, 1, tzinfo=UTC),
            needs=[_NEED],
            domain="energy",
            profile=_PROFILE,
        )
    )
    await store.save_question_records([make_record("q-1").model_copy(update={"stage": "ideation"})])
    halves = _ScriptedIdeaHalves([(False, [_proposal("A")]), (True, second_proposals)])
    runs = QuestionRuns(
        store,
        QuestionPauseShell(str(tmp_path / "cp.db")),
        FakeGapHalves([]),
        halves,  # type: ignore[arg-type]
    )
    state = AppState()
    state.set_store(store)
    state.set_profile(_PROFILE)
    monkeypatch.setattr("whitespace.api.state.app_state", state)

    first_router = _ScriptedRouter(
        [
            [
                ("run_ideation", {"selected_titles": ["Gap A"]}),
                ("run_ideation", {"selected_titles": ["Gap A"]}),
            ]
        ]
    )
    first = await handlers._run_orchestrator(
        "job-1",
        {"intent": "Ideate", "selected_titles": ["Gap A"], "ask_questions": True},
        _FakePipeline(store, runs, first_router),  # type: ignore[arg-type]
    )
    assert first["status"] == "awaiting_answers"

    answer_router = _ScriptedRouter([[("submit_question_answers", {})]])
    resumed = await handlers._run_orchestrator(
        "job-2",
        {
            "intent": "Continue",
            "question_answers": [{"question_id": "q-1", "answer": "Pouch cells"}],
        },
        _FakePipeline(store, runs, answer_router),  # type: ignore[arg-type]
    )
    return resumed, store


async def test_answering_a_paused_second_call_returns_earlier_and_new_proposals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resumed, store = await _run_two_call_scenario(tmp_path, monkeypatch, [_proposal("B")])

    assert resumed["status"] == "done"
    assert [p["title"] for p in resumed["proposals"]] == ["A", "B"]
    stored = await store.list_idea_runs("gap-1")
    reloaded = [p.title for run in reversed(stored) if run.job_id == "job-1" for p in run.proposals]
    assert reloaded == ["A", "B"]


async def test_answering_a_paused_second_call_with_no_new_proposals_keeps_earlier_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resumed, _ = await _run_two_call_scenario(tmp_path, monkeypatch, [])

    assert resumed["status"] == "done"
    assert [p["title"] for p in resumed["proposals"]] == ["A"]
