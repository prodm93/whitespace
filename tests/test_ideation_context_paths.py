"""Each way into ideation searches for the selected needs and hands over that evidence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from _ideation_evidence_helpers import need
from _ideation_retrieval_fakes import ScriptedGraph, edge
from _pipeline_questions_helpers import _pipeline
from test_ideation_halves import _council
from test_pipeline_questions import _PAUSED, FakeRuns
from test_pipeline_questions_store import _real_pipeline

from whitespace.orchestration._ideation_council_state import (
    dump_ideation_state,
    load_ideation_state,
)
from whitespace.orchestration._question_types import PausedForQuestions
from whitespace.orchestration.pipeline import Pipeline
from whitespace.retrieval_errors import RetrievalFatalError
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.schemas.question import UserAnswer
from whitespace.store.sqlite_store import SqliteSessionStore

_PROFILE = ProfessionalProfile(hard_skills=["Calibration"])
_SELECTED = [
    need("Sensor", why_unmet="Lag during exercise", matching_skills=["Calibration"]),
    need("Sensor", why_unmet="Fails when wet"),
]
_QUERIES = ["Sensor Fails when wet", "Sensor Lag during exercise Calibration"]


def _graph() -> ScriptedGraph:
    return ScriptedGraph({"exercise": [edge("lag", "paper")], "wet": [edge("glue")]})


def _assert_covers_the_selection(text: str, evidence: dict[str, Any]) -> None:
    assert '"fact lag"' in text and '"fact glue"' in text
    assert [(c["position"], c["status"]) for c in evidence["coverage"]] == [
        (1, "hits"),
        (2, "hits"),
    ]


@pytest.mark.parametrize("entry", ["ideate", "ideate_with_questions"])
async def test_a_direct_run_gives_the_council_evidence_for_each_need(entry: str) -> None:
    graph = _graph()
    pipeline = _pipeline(graph=graph)

    await getattr(pipeline, entry)(_SELECTED, _PROFILE, fresh_start=True)

    assert sorted(graph.queries) == _QUERIES
    call = pipeline._ideation_council.run.await_args  # type: ignore[attr-defined]
    assert call.args[0] == _SELECTED
    _assert_covers_the_selection(call.args[1], call.kwargs["prepared"].pack.model_dump())
    pipeline._context_agent.run.assert_not_awaited()  # type: ignore[attr-defined]


async def test_a_run_with_questions_saves_the_evidence_with_its_first_state() -> None:
    graph, runs = _graph(), FakeRuns(_PAUSED)
    pipeline = _pipeline(runs, graph=graph)

    await pipeline.ideate_with_questions(_SELECTED, _PROFILE, run_id="job-1", fresh_start=True)

    state = json.loads(json.dumps(runs.started[0][2]))
    _assert_covers_the_selection(state["graph_context"], state["initial_evidence"])
    assert dump_ideation_state(load_ideation_state(state)) == state
    assert sorted(graph.queries) == _QUERIES
    pipeline._context_agent.run.assert_not_awaited()  # type: ignore[attr-defined]


async def test_a_paused_run_resumes_with_the_evidence_it_was_saved_with(tmp_path: Path) -> None:
    pipeline, _store, _runs = await _real_pipeline(tmp_path)
    graph = _graph()
    pipeline._ideation_retrieval = graph.retrieval()
    paused = await pipeline.ideate_with_questions(_SELECTED, _PROFILE, run_id="job-1")
    assert isinstance(paused, PausedForQuestions)
    searched = len(graph.queries)

    answers = [
        UserAnswer(question_id=q.question_id, status="answered", answer="Pouch cells")
        for q in paused.questions
    ]
    await pipeline.resume_questions(answers)

    critic = pipeline._ideation_council._critic.run  # type: ignore[attr-defined]
    assert '"fact lag"' in critic.await_args.kwargs["evidence"]
    assert len(graph.queries) == searched == 2


def _staged(graph: ScriptedGraph, store: SqliteSessionStore | None = None) -> Pipeline:
    pipeline = _pipeline(store=store, graph=graph)
    pipeline._ideation_council = _council().graph
    return pipeline


async def test_the_staged_first_half_searches_for_the_needs_it_is_given() -> None:
    graph = _graph()

    state = await _staged(graph).ideation_stages.first(_SELECTED, _PROFILE, fresh_start=True)

    state = json.loads(json.dumps(state))
    _assert_covers_the_selection(state["graph_context"], state["initial_evidence"])
    assert sorted(graph.queries) == _QUERIES


async def test_a_first_half_with_finished_retrieval_makes_no_search() -> None:
    graph = _graph()
    stages = _staged(graph).ideation_stages
    assert stages.retrieval is not None
    completed = await stages.retrieval.collect(_SELECTED, _PROFILE)
    graph.queries.clear()

    state = await stages.first(_SELECTED, _PROFILE, fresh_start=True, completed=completed)

    assert graph.queries == []
    assert '"fact lag"' in state["graph_context"]


@pytest.mark.parametrize("fresh", [True, False])
async def test_earlier_ideas_are_given_once_and_kept_apart_from_the_evidence(
    tmp_path: Path, fresh: bool
) -> None:
    store = SqliteSessionStore(tmp_path / "s.db")
    await store.save_discards(
        "old", "idea", [{"title": "Gas sniffer", "description": "d", "reason": "dup"}]
    )

    state = await _staged(_graph(), store).ideation_stages.first(
        _SELECTED, _PROFILE, fresh_start=fresh
    )

    times = 0 if fresh else 1
    assert state["graph_context"].count("ALREADY GENERATED OR REJECTED IDEAS") == times
    assert state["negative_context"].count("Gas sniffer") == times
    assert "Gas sniffer" not in json.dumps(state["initial_evidence"])


async def test_a_refused_graph_ends_the_run_before_the_council() -> None:
    graph = ScriptedGraph({"Sensor": RetrievalFatalError("no")})
    pipeline = _pipeline(graph=graph)

    with pytest.raises(RetrievalFatalError):
        await pipeline.ideate(_SELECTED, _PROFILE)

    pipeline._ideation_council.run.assert_not_awaited()  # type: ignore[attr-defined]


async def test_a_pipeline_without_retrieval_never_falls_back_to_a_general_search() -> None:
    pipeline = _pipeline()
    pipeline._ideation_retrieval = None

    with pytest.raises(RuntimeError):
        await pipeline.ideate(_SELECTED, _PROFILE)

    pipeline._context_agent.run.assert_not_awaited()  # type: ignore[attr-defined]
    pipeline._ideation_council.run.assert_not_awaited()  # type: ignore[attr-defined]
