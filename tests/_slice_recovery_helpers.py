"""Shared fakes for SaaS slice recovery and deferred identification discard tests."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

from whitespace.orchestration._gap_stages import GapStages
from whitespace.orchestration._research_stage import ResearchStage
from whitespace.orchestration.gap_council_graph import GapCouncilGraph
from whitespace.schemas.critique import CriticAssessment, CriticReport
from whitespace.schemas.gap import CandidateGap, GapExploration, UnmetNeed
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.schemas.research import RawFinding
from whitespace.store.sqlite_store import SqliteSessionStore
from whitespace.tools.dedup import SemanticDeduplicator
from whitespace.tools.normaliser import Normaliser


class ScriptedEmbedder:
    """Embedder whose calls follow a scripted list of behaviors (vectors or exceptions)."""

    def __init__(self, script: list[dict[str, list[float]] | Exception]) -> None:
        self._script = list(script)
        self.calls = 0

    async def create_batch(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        step = self._script.pop(0) if len(self._script) > 1 else self._script[0]
        if isinstance(step, Exception):
            raise step
        return [step.get(text, [0.0, 1.0]) for text in texts]


def make_gap_stages(
    store: SqliteSessionStore,
    embedder: Any,
    *,
    search_findings: list[RawFinding],
    identifier_outputs: list[list[CandidateGap]],
) -> GapStages:
    ident = MagicMock()
    ident.role_name = "gap_identifier_1"
    ident.craft_queries = AsyncMock(return_value=["q1"])
    outputs = [
        GapExploration(gaps=gaps, findings="trail", proposed_questions=[])
        for gaps in identifier_outputs
    ]
    call_idx = 0

    async def run_ident(*_a: Any, **_kw: Any) -> GapExploration:
        nonlocal call_idx
        out = outputs[min(call_idx, len(outputs) - 1)]
        call_idx += 1
        return out

    ident.run = AsyncMock(side_effect=run_ident)

    critic = MagicMock()

    async def run_critic(cands: list[CandidateGap], *_a: Any, **_kw: Any) -> CriticReport:
        return CriticReport(
            assessments=[
                CriticAssessment(candidate_id=c.candidate_id, verdict="keep", scores={"novelty": 4})
                for c in cands
            ],
            ranking=[c.candidate_id for c in cands],
        )

    critic.run = AsyncMock(side_effect=run_critic)

    synth = MagicMock()

    async def run_synth(
        cands: list[CandidateGap], report: CriticReport, *_a: Any, **_kw: Any
    ) -> list[UnmetNeed]:
        by_id = {c.candidate_id: c for c in cands}
        return [
            UnmetNeed(
                title=by_id[cid].title,
                description=by_id[cid].description,
                why_unmet="unmet",
                current_state="existing",
                evidence="ev",
                user_fit="fit",
                confidence="high",
                source_candidates=[cid],
            )
            for cid in report.ranking
            if cid in by_id
        ]

    synth.run = AsyncMock(side_effect=run_synth)

    prior_art = MagicMock()
    prior_art.research = AsyncMock(return_value=search_findings)

    ingest = MagicMock()
    ingest.infer_ontology = AsyncMock(return_value=OntologyDefinition())
    ingest.item_names = MagicMock(side_effect=lambda _d, findings: [f.title for f in findings])
    ingest.build = AsyncMock(
        return_value=MagicMock(documents_processed=1, failed_files=[], pending=[])
    )

    graphiti = MagicMock()
    graphiti.graphiti.embedder = embedder
    dedup = SemanticDeduplicator(graphiti)
    research = ResearchStage(prior_art, dedup, Normaliser(), ingest, store=store)
    council = GapCouncilGraph([ident], critic, synth, research)
    return GapStages(council, store, dedup)
