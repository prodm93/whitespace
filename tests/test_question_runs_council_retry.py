"""Retries of a paused run through the real gap council: a critic kill is stored once."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from _question_retry_helpers import FIRST, OTHER, FailOnce
from _question_runs_helpers import make_record

from whitespace.agents.council.gap_critic import GapCritic
from whitespace.agents.council.gap_identifier import GapIdentifier
from whitespace.agents.council.gap_synthesiser import GapSynthesiser
from whitespace.agents.council.question_gate import QuestionGate
from whitespace.orchestration._council_halves import GapHalves
from whitespace.orchestration._gap_council_state import build_initial_gap_state, dump_mid_state
from whitespace.orchestration._question_pause import QuestionPauseShell
from whitespace.orchestration._question_runs import QuestionRuns
from whitespace.orchestration._question_types import AnswersLocked
from whitespace.orchestration._research_stage import ResearchStage, RunMemory
from whitespace.orchestration.gap_council_graph import GapCouncilGraph
from whitespace.schemas.critique import CriticAssessment, CriticReport
from whitespace.schemas.gap import CandidateGap, GapExploration, UnmetNeed
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.schemas.question import GateDecision, ProposedQuestion
from whitespace.store.sqlite_store import SqliteSessionStore


def _kill_x_then(keep_after: bool) -> Any:
    calls = {"n": 0}

    def report(candidates: list[Any], *_a: Any, **_kw: Any) -> CriticReport:
        calls["n"] += 1
        kill_x = not (keep_after and calls["n"] > 1)
        assessments = [
            CriticAssessment(
                candidate_id=c.candidate_id,
                verdict="kill" if kill_x and c.title == "Kiln sealing" else "keep",
                scores={"specificity": 8},
                objections="Covered by US1234567" if c.title == "Kiln sealing" else "",
            )
            for c in candidates
        ]
        ranking = [c.candidate_id for c in candidates if not (kill_x and c.title == "Kiln sealing")]
        return CriticReport(assessments=assessments, ranking=ranking)

    return report


async def _real_council_runs(tmp_path: Path, store: SqliteSessionStore, critic_report: Any) -> Any:
    record = make_record("q-1")
    await store.save_question_records([record])
    identifiers = []
    for role, title in (
        ("gap_identifier_1", "Heat recovery"),
        ("gap_identifier_2", "Kiln sealing"),
    ):
        identifier = MagicMock(spec=GapIdentifier)
        identifier.role_name = role
        identifier.craft_queries = AsyncMock(return_value=[f"{role} query"])
        identifier.run = AsyncMock(
            return_value=GapExploration(
                gaps=[CandidateGap(title=title, description="d", source_model="m")],
                findings="Graph evidence",
                proposed_questions=[
                    ProposedQuestion(
                        question="Which packs?",
                        purpose="clarify",
                        rationale="r",
                        hypothesis="h",
                        asker_role=role,
                    )
                ],
            )
        )
        identifiers.append(identifier)
    critic = MagicMock(spec=GapCritic)
    critic.run = AsyncMock(side_effect=critic_report)
    synthesiser = MagicMock(spec=GapSynthesiser)
    synthesiser.run = AsyncMock(
        return_value=[
            UnmetNeed(title="Heat recovery", description="d", current_state="s", why_unmet="w")
        ]
    )
    gate = MagicMock(spec=QuestionGate)
    gate.judge = AsyncMock(return_value=GateDecision(ask=True, questions=[record], reasoning=""))
    dedup = MagicMock()
    dedup.dedup = AsyncMock(side_effect=lambda findings: findings)
    dedup.similarity_matrix = AsyncMock(return_value=[[1.0, 0.0], [0.0, 1.0]])
    research = ResearchStage(
        MagicMock(research=AsyncMock(return_value=[])),
        dedup,
        MagicMock(),
        MagicMock(infer_ontology=AsyncMock(return_value=OntologyDefinition()), build=AsyncMock()),
        store,
    )
    council = GapCouncilGraph(identifiers, critic, synthesiser, research, gate)
    halves = GapHalves(council)
    runs = QuestionRuns(store, QuestionPauseShell(str(tmp_path / "cp.db")), halves, halves)
    initial = build_initial_gap_state(
        ProfessionalProfile(),
        "energy",
        [],
        keep_findings=False,
        run_id="job-1",
        run_memory=RunMemory(),
        questions_enabled=True,
    )
    await runs.start("gap", "job-1", dump_mid_state(initial))
    return runs, critic, synthesiser


async def test_a_kill_from_a_failed_attempt_is_never_stored(tmp_path: Path) -> None:
    store = SqliteSessionStore(tmp_path / "s.db")
    runs, _, synthesiser = await _real_council_runs(tmp_path, store, _kill_x_then(keep_after=True))
    synthesiser.run.side_effect = [RuntimeError("synthesis failed"), synthesiser.run.return_value]
    with pytest.raises(RuntimeError, match="synthesis failed"):
        await runs.resume(FIRST)
    assert await store.list_discards() == []

    await runs.resume(OTHER)

    assert await store.get_gap_run("job-1") is not None
    assert await store.list_discards() == []


async def test_a_kill_is_stored_once_and_edited_answers_are_refused_after_compute(
    tmp_path: Path,
) -> None:
    store = FailOnce(tmp_path / "s.db", "save_discards")
    runs, critic, _ = await _real_council_runs(tmp_path, store, _kill_x_then(keep_after=False))
    with pytest.raises(OSError, match="save_discards failed"):
        await runs.resume(FIRST)

    with pytest.raises(AnswersLocked):
        await runs.resume(OTHER)
    assert critic.run.await_count == 1
    await runs.resume(FIRST)

    discards = await store.list_discards("gap")
    assert [(d["title"], d["reason"]) for d in discards] == [
        ("Kiln sealing", "Covered by US1234567")
    ]
    assert len(await store.list_gap_runs()) == 1
