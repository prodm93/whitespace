"""The first gap half searches, then builds the graph from every file and finding."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from _graph_build_fakes import FakeEpisodes, FakeGraphiti, Graph

from whitespace.agents._graph_items import item_tag
from whitespace.agents.council.gap_critic import GapCritic
from whitespace.agents.council.gap_identifier import GapIdentifier
from whitespace.agents.council.gap_synthesiser import GapSynthesiser
from whitespace.agents.graph_agent import GraphAgent
from whitespace.config import Config
from whitespace.orchestration._gap_council_state import (
    GapCouncilState,
    dump_mid_state,
    load_mid_state,
)
from whitespace.orchestration._research_stage import ResearchStage, RunMemory
from whitespace.orchestration.gap_council_graph import GapCouncilGraph
from whitespace.orchestration.ingest_graph import IngestGraph
from whitespace.schemas.gap import CandidateGap, GapExploration
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.schemas.research import RawFinding
from whitespace.tools.document_loader import DocumentLoader
from whitespace.tools.normaliser import Normaliser


def _finding(index: int) -> RawFinding:
    return RawFinding(
        title=f"Finding {index}",
        content=f"text {index}",
        source_type="web",
        source_name=f"site{index}.org",
        query="heat recovery",
    )


def _identifier() -> MagicMock:
    identifier = MagicMock(spec=GapIdentifier)
    identifier.role_name = "gap_identifier_1"
    identifier.craft_queries = AsyncMock(return_value=["heat recovery"])
    identifier.run = AsyncMock(
        return_value=GapExploration(
            gaps=[CandidateGap(title="Heat", description="Capture heat", source_model="m")],
            findings="Graph evidence",
        )
    )
    return identifier


def _graph(research: Any) -> GapCouncilGraph:
    critic = MagicMock(spec=GapCritic)
    synthesiser = MagicMock(spec=GapSynthesiser)
    return GapCouncilGraph([_identifier()], critic, synthesiser, research)


def _initial(doc_paths: list[str]) -> GapCouncilState:
    return {
        "domain": "energy",
        "profile": ProfessionalProfile(),
        "doc_paths": doc_paths,
        "keep_findings": False,
        "run_id": "run-1",
        "run_memory": RunMemory(),
        "questions_enabled": False,
    }


async def test_the_first_half_builds_once_with_every_file_and_finding_and_keeps_them() -> None:
    findings = [_finding(1), _finding(2)]
    ontology = OntologyDefinition()
    research = MagicMock(spec=ResearchStage)
    research.research = AsyncMock(return_value=findings)
    research.infer_ontology = AsyncMock(return_value=ontology)
    research.gate_pool = AsyncMock(side_effect=lambda pool, *_args: (pool, {}))

    state = await _graph(research).run_first_half(_initial(["cv.pdf", "paper.pdf"]))

    research.ingest.assert_awaited_once_with(
        ["cv.pdf", "paper.pdf"], findings, ontology, run_id="run-1"
    )
    research.infer_ontology.assert_awaited_once_with(["cv.pdf", "paper.pdf"], findings)
    assert state["findings"] == findings
    assert "[F2]" in state["findings_text"]
    restored = load_mid_state(json.loads(json.dumps(dump_mid_state(state))))
    assert restored["findings"] == findings
    assert restored["ontology"] == ontology


async def test_an_ontology_already_in_the_state_is_not_inferred_again() -> None:
    ontology = OntologyDefinition()
    research = MagicMock(spec=ResearchStage)
    research.research = AsyncMock(return_value=[])
    research.gate_pool = AsyncMock(side_effect=lambda pool, *_args: (pool, {}))

    await _graph(research).run_first_half({**_initial([]), "ontology": ontology})

    research.infer_ontology.assert_not_awaited()
    research.ingest.assert_awaited_once_with([], [], ontology, run_id="run-1")


async def test_every_file_and_finding_reaches_add_episode_once_through_the_real_chain(
    tmp_path: Path,
) -> None:
    files = []
    for name in ("cv.txt", "notes.txt"):
        path = tmp_path / name
        path.write_text(f"Text of {name}")
        files.append(str(path))
    findings = [_finding(1), _finding(2), _finding(3)]
    prior_art = MagicMock()
    prior_art.research = AsyncMock(return_value=findings)
    dedup = MagicMock()
    dedup.dedup = AsyncMock(side_effect=lambda pool: pool)
    ontology_agent = MagicMock()
    ontology_agent.run = AsyncMock(return_value=OntologyDefinition())
    graph = Graph()
    graphiti = FakeGraphiti(graph)
    config = Config(_env_file=None, openrouter_api_key="")  # type: ignore[call-arg]
    graph_agent = GraphAgent(config, graphiti, DocumentLoader(), FakeEpisodes(graph))  # type: ignore[arg-type]
    research = ResearchStage(
        prior_art, dedup, Normaliser(), IngestGraph(ontology_agent, graph_agent)
    )

    await _graph(research).run_first_half(_initial(files))

    plain = ["cv.txt", "notes.txt", "Finding 1", "Finding 2", "Finding 3"]
    assert graphiti.single_names == [
        f"{name} #ws:{item_tag('run-1', index)}" for index, name in enumerate(plain)
    ]


async def test_the_direct_ingest_tags_its_items_under_a_run_id_it_made(tmp_path: Path) -> None:
    path = tmp_path / "cv.txt"
    path.write_text("Text of the CV")
    ontology_agent = MagicMock()
    ontology_agent.run = AsyncMock(return_value=OntologyDefinition())
    graph = Graph()
    graphiti = FakeGraphiti(graph)
    config = Config(_env_file=None, openrouter_api_key="")  # type: ignore[call-arg]
    graph_agent = GraphAgent(config, graphiti, DocumentLoader(), FakeEpisodes(graph))  # type: ignore[arg-type]

    result = await IngestGraph(ontology_agent, graph_agent).run([str(path)])

    (name,) = graphiti.single_names
    assert result.documents_processed == 1
    assert name.startswith("cv.txt #ws:") and len(name.split("#ws:")[1]) == 16
