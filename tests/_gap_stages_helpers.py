"""A gap council over a real research stage and a counting embedder, and the stage runner."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from _embedder_fakes import CountingEmbedder, FakeGraphiti

from whitespace.agents.council.gap_critic import GapCritic
from whitespace.agents.council.gap_identifier import GapIdentifier
from whitespace.agents.council.gap_synthesiser import GapSynthesiser
from whitespace.domain import IngestResult
from whitespace.orchestration._gap_stages import GapStages
from whitespace.orchestration._research_stage import ResearchStage
from whitespace.orchestration.gap_council_graph import GapCouncilGraph
from whitespace.schemas.critique import CriticAssessment, CriticReport
from whitespace.schemas.gap import CandidateGap, GapExploration, UnmetNeed
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.schemas.research import RawFinding
from whitespace.store.sqlite_store import SqliteSessionStore
from whitespace.tools._vector_cache import VectorCache
from whitespace.tools.dedup import SemanticDeduplicator
from whitespace.tools.normaliser import Normaliser

_TS = datetime(2026, 7, 1, tzinfo=UTC)
_NEED = UnmetNeed(title="Heat", description="Capture heat", current_state="c", why_unmet="w")


def _finding(index: int, domain: str | None = None, query: str = "q-new") -> RawFinding:
    return RawFinding(
        title=f"Finding {domain or 'new'} {index}",
        content=f"text {index} " * (index % 7 + 1),
        source_type="web",
        source_name=f"s{index}",
        query=query,
        found_at=_TS,
        domain=domain,
    )


def _keep(pool: list[Any], *_a: Any, **_kw: Any) -> CriticReport:
    ids = [c.candidate_id for c in pool]
    return CriticReport(
        assessments=[CriticAssessment(candidate_id=i, verdict="keep", scores={}) for i in ids],
        ranking=ids,
    )


class World:
    """One set of fakes: a council over a real research stage and a counting embedder."""

    def __init__(self, store: SqliteSessionStore, new: list[RawFinding]) -> None:
        self.store = store
        self.embedder = CountingEmbedder()
        self.dedup = SemanticDeduplicator(FakeGraphiti(self.embedder))  # type: ignore[arg-type]
        prior_art = MagicMock()
        prior_art.research = AsyncMock(return_value=new)
        self.ingest = MagicMock()
        self.ingest.infer_ontology = AsyncMock(return_value=OntologyDefinition())
        self.ingest.build = AsyncMock(
            side_effect=lambda *_a, **kw: IngestResult(documents_processed=1)
        )
        self.research = ResearchStage(prior_art, self.dedup, Normaliser(), self.ingest, store)
        identifier = MagicMock(spec=GapIdentifier)
        identifier.role_name = "gap_identifier_1"
        identifier.craft_queries = AsyncMock(return_value=["q-new"])
        identifier.run = AsyncMock(
            return_value=GapExploration(
                gaps=[CandidateGap(title="Heat", description="Capture", source_model="m")],
                findings="Graph evidence",
            )
        )
        self.identifier = identifier
        self.critic = MagicMock(spec=GapCritic)
        self.critic.run = AsyncMock(side_effect=_keep)
        synthesiser = MagicMock(spec=GapSynthesiser)
        synthesiser.run = AsyncMock(return_value=[_NEED])
        self.council = GapCouncilGraph([identifier], self.critic, synthesiser, self.research)

    def stages(self, clock: Any = None) -> GapStages:
        if clock is None:
            return GapStages(self.council, self.store, self.dedup)
        return GapStages(self.council, self.store, self.dedup, clock=clock)


def _json(value: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(value))


async def _run_stages(world: World, docs: list[str]) -> dict[str, Any]:
    stages = world.stages()
    state = _json(
        await stages.prepare(
            ProfessionalProfile(),
            "energy",
            docs,
            keep_findings=True,
            run_id="run-1",
            fresh_start=False,
        )
    )
    cache = VectorCache((await stages.embed(state, 0, seconds=100))["vectors"])
    searched = _json(await stages.search(state, cache))
    for text, vector in (await stages.embed(searched, 0, seconds=100))["vectors"].items():
        cache.put(text, vector)
    result = await stages.dedup(searched, None, cache, seconds=100)
    assert result["done"]
    built = _json(await stages.ontology(_json(result["state"])))
    total = result["items"]
    assert (await stages.build(built, 0, 1, seconds=None))["processed"] == 1
    assert (await stages.build(built, 1, total, seconds=None))["processed"] == 1
    identified = _json(await stages.identify(built, cache))
    return await stages.finish(identified)
