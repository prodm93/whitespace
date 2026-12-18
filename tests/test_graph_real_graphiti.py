"""Fresh graph ingestion verified against the real graphiti_core.Graphiti implementation."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from _graph_build_fakes import FakeEpisodes, Graph
from _real_graphiti_helpers import real_graphiti

from whitespace.agents._graph_items import GraphBuildError, item_tag
from whitespace.agents.graph_agent import GraphAgent
from whitespace.config import Config
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.schemas.patent import NormalisedDocument
from whitespace.tools.document_loader import DocumentLoader


@pytest.mark.parametrize("bulk_size", [0, 3])
async def test_fresh_profile_domain_and_finding_ingest_with_real_graphiti(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bulk_size: int
) -> None:
    profile_file = tmp_path / "cv.txt"
    profile_file.write_text("Expert in battery electrolytes", encoding="utf-8")
    domain_file = tmp_path / "patent.txt"
    domain_file.write_text("Solid state separator architecture", encoding="utf-8")
    finding = NormalisedDocument(
        title="Finding 1",
        content="Dendrite suppression",
        source_type="web",
        source_name="arXiv",
    )

    graph = Graph()
    real_g, driver = real_graphiti(graph, monkeypatch)
    wrapper = SimpleNamespace(graphiti=real_g)
    episodes = FakeEpisodes(graph)
    config = Config(  # type: ignore[call-arg]
        _env_file=None,
        openrouter_api_key="",
        graph_build_bulk_size=bulk_size,
        graph_item_seconds=30.0,
    )
    agent = GraphAgent(config, wrapper, DocumentLoader(), episodes)  # type: ignore[arg-type]

    result = await agent.run(
        [str(profile_file), str(domain_file)],
        OntologyDefinition(),
        [finding],
        run_id="run-real-g",
    )

    assert result.documents_processed == 3
    assert result.documents_failed == 0
    assert result.failed_files == []
    assert len(driver.saved_episode_names) == 3
    assert len(graph.episodes) == 3


async def test_cross_container_duplicate_episodes_are_cleaned_before_identify() -> None:
    graph = Graph()
    episodes = FakeEpisodes(graph)
    tag = item_tag("run-dup", 0)
    graph.write(f"doc.txt #ws:{tag}", linked=True)
    graph.write(f"doc.txt #ws:{tag}", linked=True)
    assert len(graph.holding(tag)) == 2

    config = Config(_env_file=None, openrouter_api_key="", graph_build_bulk_size=0)  # type: ignore[call-arg]
    agent = GraphAgent(config, MagicMock(), DocumentLoader(), episodes)  # type: ignore[arg-type]

    await agent.clean_run_duplicates("run-dup", 1)

    assert len(graph.holding(tag)) == 1


def test_gap_step_fails_when_every_graph_build_item_fails(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _gap_actions
    import _gap_step
    import _runtime
    from _durable_fakes import FakeDurableContext
    from _saas_helpers import FakePipeline, FakeStore, _profile, install_runtime
    from _saas_stage_fakes import FakeBucket, FakeGapStages, install_bucket

    stages = FakeGapStages(items=2, group=1)

    async def fail_build(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return {"processed": 0, "failed": ["doc.txt"], "pending": []}

    stages.build = fail_build  # type: ignore[method-assign]
    pipeline = FakePipeline()
    pipeline.gap_stages = stages
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    install_bucket(monkeypatch, FakeBucket())
    monkeypatch.setattr(_gap_actions, "localise_paths", AsyncMock(return_value=[]))
    converted: list[tuple[str, str]] = []
    monkeypatch.setattr(_gap_step, "_convert_reservation", lambda u, j: converted.append((u, j)))
    _runtime.run(_runtime.open_run("u1"))

    session = {"profile": _profile().model_dump(), "domain": "solar", "doc_paths": []}
    with pytest.raises(GraphBuildError):
        _gap_step._handle_gap_analysis(
            FakeDurableContext(), session, "job-all-fail", "u1", False, "required"
        )
    assert converted == []
