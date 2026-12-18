"""A BYOK job owns only the inputs it analysed and the stage it resumed."""

from typing import Any
from unittest.mock import AsyncMock

import pytest
from _saas_helpers import _DONE, FakePipeline, FakeRouter, _need, _proposal, _tc

from whitespace.api.handlers import _run_orchestrator, register_handlers
from whitespace.api.state import AppState, ProfileNotReady
from whitespace.orchestration._question_types import ResumedRun
from whitespace.queue.local_queue import LocalAsyncQueue
from whitespace.schemas.profile import ProfessionalProfile


@pytest.fixture
def state(monkeypatch: pytest.MonkeyPatch) -> AppState:
    state = AppState()
    monkeypatch.setattr("whitespace.api.state.app_state", state)
    return state


def _pipeline(*names: str) -> Any:
    pipeline: Any = FakePipeline()
    pipeline.pending_questions = AsyncMock(return_value=None)
    pipeline.analyse_gaps = AsyncMock(return_value=[_need("Unrelated")])
    calls = [
        {"id": str(i), "name": name, "arguments": {"domain": "C"} if name == "stage" else {}}
        for i, name in enumerate(("get_status", *names))
    ]
    bundle = {"content": "", "tool_calls": calls, "stop_reason": "tool_use"}
    pipeline.router = FakeRouter([bundle, _tc("run_gap_analysis"), _DONE])
    return pipeline


async def _run(pipeline: Any, **kwargs: Any) -> dict[str, Any]:
    return await _run_orchestrator(
        "j", {"intent": "continue", "ask_questions": False, **kwargs}, pipeline
    )


@pytest.mark.parametrize("finish_b_first", [True, False])
async def test_replacement_during_extraction(state: AppState, finish_b_first: bool) -> None:
    queue = LocalAsyncQueue()
    register_handlers(queue)

    async def upload(name: str) -> None:
        await queue._handlers["ingest"](
            name, {"profile_paths": [name + ".pdf"], "domain_keywords": [name]}
        )

    a = _pipeline("extract_profile", "run_gap_analysis")
    b = _pipeline("extract_profile", "run_gap_analysis")
    current = ProfessionalProfile(hard_skills=["B"])
    b.extract_profile = AsyncMock(return_value=current)

    async def replace(paths: list[str]) -> ProfessionalProfile:
        assert paths == ["A.pdf"]
        await upload("B")
        if finish_b_first:
            await _run(b, ingest_job_id="B")
        return ProfessionalProfile(hard_skills=["A"])

    a.extract_profile = replace
    await upload("A")
    await _run(a, ingest_job_id="A")
    assert a.analyse_gaps.await_args.args[0].hard_skills == ["A"]
    if not finish_b_first:
        assert not state.is_ingest_consumed()
        with pytest.raises(ProfileNotReady):
            state.get_profile()
        await _run(b, ingest_job_id="B")
    b.extract_profile.assert_awaited_once_with(["B.pdf"])
    assert b.analyse_gaps.await_args.args == (current, "B", ["B.pdf"])
    assert state.get_profile() == current
    assert state.is_ingest_consumed()


async def test_stage_after_analysis_stays_pending(state: AppState) -> None:
    state.set_profile(ProfessionalProfile())
    state.set_pending_ingest("B", [], False)
    pipeline = _pipeline("run_gap_analysis", "stage")
    await _run(pipeline)
    pipeline.analyse_gaps.assert_awaited_once()
    assert pipeline.analyse_gaps.await_args.args[1] == "B"
    assert state.get_pending_ingest() == ("C", [], False)
    assert not state.is_ingest_consumed()


@pytest.mark.parametrize("stage,empty", [("gap", False), ("ideation", False), ("ideation", True)])
@pytest.mark.parametrize("bundled", [True, False])
async def test_only_resumed_work_runs(
    state: AppState, stage: str, empty: bool, bundled: bool
) -> None:
    state.set_profile(ProfessionalProfile())
    state.set_pending_ingest("B", [], False)
    extra = ("run_gap_analysis", "stage", "extract_profile", "submit_question_answers")
    pipeline = _pipeline("submit_question_answers", *(extra if bundled else ()))
    needs = [_need("Gap A")] if stage == "gap" else []
    proposals = [_proposal("Idea A")] if stage == "ideation" and not empty else []
    pipeline.resume_questions = AsyncMock(
        return_value=ResumedRun(stage=stage, needs=needs, proposals=proposals)
    )
    result = await _run(pipeline, question_answers=[{"question_id": "q", "answer": "yes"}])
    pipeline.resume_questions.assert_awaited_once()
    pipeline.analyse_gaps.assert_not_awaited()
    pipeline.pending_questions.assert_not_awaited()
    assert pipeline.router._i == 1
    assert result["status"] == ("awaiting_selection" if needs else "done")
    assert result["needs"] == [n.model_dump() for n in needs]
    assert result["proposals"] == [p.model_dump() for p in proposals]
    assert state.get_pending_ingest() == ("B", [], False)
    assert not state.is_ingest_consumed()
