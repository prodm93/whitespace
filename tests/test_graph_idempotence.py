"""Persistence-boundary single-item idempotence under competing writers."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from _graph_build_fakes import documents
from _neo4j_constraint_fakes import ConstraintNeo4jClient, DbEpisodes
from neo4j.exceptions import ConstraintError

from whitespace.agents.graph_agent import GraphAgent
from whitespace.config import Config
from whitespace.graph.graphiti_client import GraphitiClient
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.tools.document_loader import DocumentLoader


async def test_persistence_boundary_rejects_late_commit_after_sweep_without_uuid_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import graphiti_core.graphiti as gmod
    from _real_graphiti_helpers import _FakeEmbedder, _FakeLLM, _FakeReranker
    from graphiti_core import Graphiti

    from whitespace.graph._idempotent_driver import IdempotentNeo4jDriver

    db = ConstraintNeo4jClient()
    monkeypatch.setattr(
        "graphiti_core.driver.neo4j_driver.AsyncGraphDatabase.driver", lambda **_kw: db
    )
    driver = IdempotentNeo4jDriver(uri="bolt://localhost:7687", user="neo4j", password="pw")
    await driver.build_indices_and_constraints()
    assert "ws_item_key" in db.constraints

    g = Graphiti(
        graph_driver=driver,
        llm_client=_FakeLLM(),
        embedder=_FakeEmbedder(),
        cross_encoder=_FakeReranker(),
        store_raw_episode_content=True,
    )
    monkeypatch.setattr(gmod, "extract_nodes", AsyncMock(return_value=([], {})))
    monkeypatch.setattr(gmod, "resolve_extracted_nodes", AsyncMock(return_value=([], {}, [])))
    monkeypatch.setattr(gmod, "extract_edges", AsyncMock(return_value=([], [])))
    monkeypatch.setattr(gmod, "resolve_extracted_edges", AsyncMock(return_value=([], [], [])))
    monkeypatch.setattr(gmod, "extract_attributes_from_nodes", AsyncMock(return_value=[]))
    monkeypatch.setattr(gmod, "build_episodic_edges", MagicMock(return_value=[]))

    orig_bulk = gmod.add_nodes_and_edges_bulk
    captured_tx: list[Any] = []

    async def _intercept_first_writer(*args: Any, **kwargs: Any) -> None:
        if not captured_tx:
            captured_tx.append((args, kwargs))
            raise RuntimeError("lost response before commit visible")
        await orig_bulk(*args, **kwargs)

    monkeypatch.setattr(gmod, "add_nodes_and_edges_bulk", _intercept_first_writer)

    cfg = Config(
        _env_file=None,
        openrouter_api_key="",
        graph_build_bulk_size=0,
        graphiti_namespace="tenant_a",
    )  # type: ignore[call-arg]
    wrapper = MagicMock(graphiti=g)
    writer_a = GraphAgent(cfg, wrapper, DocumentLoader(), DbEpisodes(db))  # type: ignore[arg-type]
    writer_b = GraphAgent(cfg, wrapper, DocumentLoader(), DbEpisodes(db))  # type: ignore[arg-type]

    res_a = await writer_a.run([], OntologyDefinition(), documents(1), run_id="run-1", stop=1)
    assert res_a.documents_failed == 1
    assert len(db.nodes) == 0

    res_b = await writer_b.run([], OntologyDefinition(), documents(1), run_id="run-1", stop=1)
    assert res_b.documents_processed == 1
    assert len(db.nodes) == 1
    await writer_b.clean_run_duplicates("run-1", 1)

    # Writer A's orphaned DB commit arrives AFTER every sweep and cannot run cleanup.
    saved_args, saved_kwargs = captured_tx[0]
    with pytest.raises(ConstraintError):
        await orig_bulk(*saved_args, **saved_kwargs)
    assert len(db.nodes) == 1

    # Different tenant and different run never collide.
    cfg_other = Config(
        _env_file=None,
        openrouter_api_key="",
        graph_build_bulk_size=0,
        graphiti_namespace="tenant_b",
    )  # type: ignore[call-arg]
    other = GraphAgent(cfg_other, wrapper, DocumentLoader(), DbEpisodes(db))  # type: ignore[arg-type]
    assert (
        await other.run([], OntologyDefinition(), documents(1), run_id="run-1", stop=1)
    ).documents_processed == 1
    assert (
        await writer_b.run([], OntologyDefinition(), documents(1), run_id="run-2", stop=1)
    ).documents_processed == 1
    assert len(db.nodes) == 3

    client = GraphitiClient(cfg, MagicMock())
    assert isinstance(client._driver(), IdempotentNeo4jDriver)

    # Reverse order: competing writer hits ConstraintError when item already committed;
    # recovery sees the existing episode and counts processed=1 with no duplicate.
    blind = DbEpisodes(db)
    first_check = [True]
    orig_tagged = blind.tagged

    async def _stale_first_read(group_id: str, tags: list[str]) -> list[dict[str, Any]]:
        if first_check[0]:
            first_check[0] = False
            return []
        return await orig_tagged(group_id, tags)

    blind.tagged = _stale_first_read  # type: ignore[method-assign]
    racer = GraphAgent(cfg, wrapper, DocumentLoader(), blind)  # type: ignore[arg-type]
    raced = await racer.run([], OntologyDefinition(), documents(1), run_id="run-1", stop=1)
    assert raced.documents_processed == 1
    assert raced.documents_failed == 0
    assert len(db.nodes) == 3
