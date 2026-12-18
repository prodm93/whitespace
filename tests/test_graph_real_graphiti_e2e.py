"""End-to-end SaaS gap controller through real Graphiti 0.31.2 ingestion."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from _durable_fakes import FakeDurableContext
from _graph_build_fakes import FakeEpisodes, Graph
from _real_graphiti_helpers import real_graphiti
from _saas_helpers import FakePipeline, _profile, install_runtime
from _saas_stage_fakes import FakeBucket, install_bucket

from whitespace.agents.graph_agent import GraphAgent
from whitespace.config import Config
from whitespace.orchestration._gap_stages import GapStages
from whitespace.orchestration._research_stage import ResearchStage
from whitespace.orchestration.gap_council_graph import GapCouncilGraph
from whitespace.orchestration.ingest_graph import IngestGraph
from whitespace.schemas.critique import CriticAssessment, CriticReport
from whitespace.schemas.gap import CandidateGap, GapExploration, UnmetNeed
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.schemas.research import RawFinding
from whitespace.store.sqlite_store import SqliteSessionStore
from whitespace.tools.dedup import SemanticDeduplicator
from whitespace.tools.document_loader import DocumentLoader
from whitespace.tools.normaliser import Normaliser


def test_full_saas_gap_controller_ingests_profile_domain_and_finding_via_real_graphiti(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _gap_actions
    import _gap_step
    import _runtime

    profile_file = tmp_path / "cv.txt"
    profile_file.write_text("Solid state electrolyte specialist", encoding="utf-8")
    domain_file = tmp_path / "patent.txt"
    domain_file.write_text("Ceramic separator manufacturing", encoding="utf-8")
    finding = RawFinding(
        title="Finding 1",
        content="Sintering lowers interfacial resistance",
        query="q1",
        source_type="paper",
        source_name="arXiv",
    )

    graph = Graph()
    real_g, driver = real_graphiti(graph, monkeypatch)
    wrapper = SimpleNamespace(graphiti=real_g)
    episodes = FakeEpisodes(graph)
    config = Config(  # type: ignore[call-arg]
        _env_file=None, openrouter_api_key="", graph_build_bulk_size=0, graph_item_seconds=30.0
    )
    graph_agent = GraphAgent(config, wrapper, DocumentLoader(), episodes)  # type: ignore[arg-type]
    ontology_agent = MagicMock()
    ontology_agent.run = AsyncMock(return_value=OntologyDefinition())
    ingest = IngestGraph(ontology_agent, graph_agent)

    prior_art = MagicMock()
    prior_art.research = AsyncMock(return_value=[finding])
    dedup = SemanticDeduplicator(wrapper)  # type: ignore[arg-type]
    store = SqliteSessionStore(str(tmp_path / "e2e.sqlite"))
    research = ResearchStage(prior_art, dedup, Normaliser(), ingest, store=store)

    ident = MagicMock()
    ident.role_name = "gap_identifier_1"
    ident.craft_queries = AsyncMock(return_value=["q1"])
    ident.run = AsyncMock(
        return_value=GapExploration(
            gaps=[
                CandidateGap(
                    title="Separator interface",
                    description="Interfacial resistance at low pressure",
                    why_unmet="No scalable coating",
                    evidence=["Finding 1"],
                    source_model="m1",
                )
            ],
            findings="trail",
            proposed_questions=[],
        )
    )
    critic = MagicMock()
    critic.run = AsyncMock(
        return_value=CriticReport(
            assessments=[
                CriticAssessment(candidate_id="C1", verdict="keep", scores={"novelty": 5})
            ],
            ranking=["C1"],
        )
    )
    synth = MagicMock()
    synth.run = AsyncMock(
        return_value=[
            UnmetNeed(
                title="Separator interface",
                description="Interfacial resistance at low pressure",
                why_unmet="No scalable coating",
                current_state="High pressure required",
                evidence="Finding 1",
                user_fit="Electrolyte specialist",
                confidence="high",
                source_candidates=["C1"],
            )
        ]
    )
    council = GapCouncilGraph([ident], critic, synth, research)
    stages = GapStages(council, store, dedup)

    pipeline = FakePipeline()
    pipeline.gap_stages = stages
    install_runtime(monkeypatch, pipeline, store, request)
    install_bucket(monkeypatch, FakeBucket())

    async def _local(keys: list[str], _owner: str, **_kw: Any) -> list[str]:
        return [str(profile_file), str(domain_file)]

    monkeypatch.setattr(_gap_actions, "localise_paths", _local)
    converted: list[str] = []
    monkeypatch.setattr(_gap_step, "_convert_reservation", lambda _u, j: converted.append(j))
    _runtime.run(_runtime.open_run("u1"))

    session: dict[str, Any] = {
        "profile": _profile().model_dump(),
        "domain": "batteries",
        "profile_paths": ["uploads/u1/cv.txt"],
        "doc_paths": ["uploads/u1/patent.txt"],
    }
    _gap_step._handle_gap_analysis(
        FakeDurableContext(), session, "job-real-e2e", "u1", False, "required"
    )

    assert len(driver.saved_episode_names) == 3
    assert len(graph.episodes) == 3
    assert session["need_titles"] == ["Separator interface"]
    assert converted == ["job-real-e2e"]
