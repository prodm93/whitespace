"""A one-identifier gap council with mocked members and research, for tests of its halves."""

from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock

from whitespace.agents.council.gap_critic import GapCritic
from whitespace.agents.council.gap_identifier import GapIdentifier
from whitespace.agents.council.gap_synthesiser import GapSynthesiser
from whitespace.orchestration._gap_council_state import GapCouncilState
from whitespace.orchestration._research_stage import ResearchStage, RunMemory
from whitespace.orchestration.gap_council_graph import GapCouncilGraph
from whitespace.schemas.critique import CriticAssessment, CriticReport, Verdict
from whitespace.schemas.gap import CandidateGap, GapExploration, UnmetNeed
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.schemas.question import ProposedQuestion


@dataclass
class Council:
    graph: GapCouncilGraph
    identifier: MagicMock
    critic: MagicMock
    synthesiser: MagicMock
    research: MagicMock
    initial: GapCouncilState
    need: UnmetNeed


def make_halves_council() -> Council:
    """One identifier proposing one gap and one question; the critic keeps it."""
    candidate = CandidateGap(
        title="Heat recovery", description="Capture waste heat", source_model="m"
    )
    question = ProposedQuestion(
        question="Is waste heat available?",
        purpose="unlock",
        rationale="Determines whether recovery is possible",
        hypothesis="Heat is available",
        asker_role="gap_identifier_1",
        related_candidate_title=candidate.title,
    )
    identifier = MagicMock(spec=GapIdentifier)
    identifier.role_name = "gap_identifier_1"
    identifier.craft_queries = AsyncMock(return_value=["heat recovery"])
    identifier.run = AsyncMock(
        return_value=GapExploration(
            gaps=[candidate], findings="Graph evidence", proposed_questions=[question]
        )
    )
    identifier.revise = AsyncMock(return_value=[])
    critic = MagicMock(spec=GapCritic)
    critic.run = AsyncMock(return_value=report("keep"))
    need = UnmetNeed(
        title=candidate.title,
        description=candidate.description,
        current_state="Heat is vented",
        why_unmet="No recovery system",
    )
    synthesiser = MagicMock(spec=GapSynthesiser)
    synthesiser.run = AsyncMock(return_value=[need])
    research = MagicMock(spec=ResearchStage)
    research.research = AsyncMock(return_value=[])
    research.infer_ontology = AsyncMock(return_value=OntologyDefinition())
    research.gate_pool = AsyncMock(
        side_effect=lambda pool, *_args: (pool, {"gap_identifier_1-1": "near prior work"})
    )
    initial: GapCouncilState = {
        "domain": "energy",
        "profile": ProfessionalProfile(),
        "doc_paths": ["profile.pdf"],
        "keep_findings": True,
        "run_id": "run-1",
        "run_memory": RunMemory(prior_queries=["old query"], memory="Prior gaps"),
    }
    graph = GapCouncilGraph([identifier], critic, synthesiser, research)
    return Council(graph, identifier, critic, synthesiser, research, initial, need)


def report(verdict: Verdict) -> CriticReport:
    return CriticReport(
        assessments=[
            CriticAssessment(
                candidate_id="gap_identifier_1-1",
                verdict=verdict,
                scores={"specificity": 8},
                feedback_for_originator="Explain the heat exchanger",
            )
        ],
        ranking=["gap_identifier_1-1"],
    )
