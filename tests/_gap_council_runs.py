"""A real gap council on fake agents, and the state that its runs start from."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

from _question_runs_helpers import make_record

from whitespace.agents.council.gap_critic import GapCritic
from whitespace.agents.council.gap_identifier import GapIdentifier
from whitespace.agents.council.gap_synthesiser import GapSynthesiser
from whitespace.agents.council.question_gate import QuestionGate
from whitespace.orchestration._gap_council_state import GapCouncilState, build_initial_gap_state
from whitespace.orchestration._research_stage import ResearchStage, RunMemory
from whitespace.orchestration.gap_council_graph import GapCouncilGraph
from whitespace.schemas.critique import CriticAssessment, CriticReport
from whitespace.schemas.gap import CandidateGap, GapExploration, UnmetNeed
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.schemas.question import GateDecision, ProposedQuestion
from whitespace.store.sqlite_store import SqliteSessionStore


def kill_x_then(keep_after: bool) -> Any:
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


def real_council(
    store: SqliteSessionStore, critic_report: Any
) -> tuple[GapCouncilGraph, MagicMock, MagicMock]:
    """The council, its critic and its writer; it asks question ``q-1``."""
    record = make_record("q-1")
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
    return GapCouncilGraph(identifiers, critic, synthesiser, research, gate), critic, synthesiser


def initial_state() -> GapCouncilState:
    return build_initial_gap_state(
        ProfessionalProfile(),
        "energy",
        [],
        keep_findings=False,
        run_id="job-1",
        run_memory=RunMemory(),
        questions_enabled=True,
    )
