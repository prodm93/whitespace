"""Shared real Graphiti 0.31.2 harness for fresh-ingestion tests."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from _graph_build_fakes import Graph
from graphiti_core import Graphiti
from graphiti_core.cross_encoder.client import CrossEncoderClient
from graphiti_core.driver.driver import GraphDriver, GraphProvider
from graphiti_core.embedder.client import EmbedderClient
from graphiti_core.llm_client.client import LLMClient
from graphiti_core.llm_client.config import LLMConfig


class FakeDriver(GraphDriver):
    """Minimal Graphiti driver double returning empty records on lookup and tracking saves."""

    provider = GraphProvider.NEO4J
    _database = "neo4j"

    def __init__(self, graph: Graph) -> None:
        self.graph = graph
        self.saved_episode_names: list[str] = []

    def clone(self, database: str) -> FakeDriver:
        return self

    def session(self, database: str | None = None) -> Any:
        return MagicMock()

    async def close(self) -> None:
        pass

    async def delete_all_indexes(self) -> None:
        pass

    async def build_indices_and_constraints(self, delete_existing: bool = False) -> None:
        pass

    async def execute_query(self, cypher_query_: Any, **kwargs: Any) -> Any:
        return [], None, None


class _FakeEmbedder(EmbedderClient):
    async def create(self, input_data: Any) -> list[float]:
        return [0.1, 0.2]

    async def create_batch(self, input_data_list: list[str]) -> list[list[float]]:
        return [[0.1, 0.2] for _ in input_data_list]


class _FakeReranker(CrossEncoderClient):
    async def rank(self, query: str, passages: list[str]) -> list[tuple[str, float]]:
        return [(p, 1.0) for p in passages]


class _FakeLLM(LLMClient):
    def __init__(self) -> None:
        super().__init__(LLMConfig(api_key="test", model="test"))

    async def _generate_response(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
        return {"extracted_entities": [], "edges": [], "summary": ""}


def real_graphiti(graph: Graph, monkeypatch: pytest.MonkeyPatch) -> tuple[Graphiti, FakeDriver]:
    """Construct real graphiti_core.Graphiti with LLM extraction stubbed and real episode paths."""
    import graphiti_core.graphiti as gmod

    driver = FakeDriver(graph)
    g = Graphiti(
        graph_driver=driver,  # type: ignore[arg-type]
        llm_client=_FakeLLM(),  # type: ignore[arg-type]
        embedder=_FakeEmbedder(),  # type: ignore[arg-type]
        cross_encoder=_FakeReranker(),  # type: ignore[arg-type]
        store_raw_episode_content=True,
    )
    monkeypatch.setattr(gmod, "extract_nodes", AsyncMock(return_value=([], {})))
    monkeypatch.setattr(gmod, "resolve_extracted_nodes", AsyncMock(return_value=([], {}, [])))
    monkeypatch.setattr(gmod, "extract_edges", AsyncMock(return_value=([], [])))
    monkeypatch.setattr(gmod, "resolve_extracted_edges", AsyncMock(return_value=([], [], [])))
    monkeypatch.setattr(gmod, "extract_attributes_from_nodes", AsyncMock(return_value=[]))
    monkeypatch.setattr(gmod, "build_episodic_edges", MagicMock(return_value=[]))

    async def _record_bulk(_drv: Any, episodes: list[Any], *_a: Any, **_kw: Any) -> None:
        for ep in episodes:
            driver.saved_episode_names.append(ep.name)
            graph.write(ep.name, linked=True)

    monkeypatch.setattr(gmod, "add_nodes_and_edges_bulk", _record_bulk)
    monkeypatch.setattr(gmod, "dedupe_edges_bulk", AsyncMock(return_value={}))
    monkeypatch.setattr(gmod, "retrieve_previous_episodes_bulk", AsyncMock(return_value={}))
    monkeypatch.setattr(g, "_extract_and_dedupe_nodes_bulk", AsyncMock(return_value=({}, {}, [])))
    monkeypatch.setattr(
        g, "_resolve_nodes_and_edges_bulk", AsyncMock(return_value=([], [], [], {}))
    )
    return g, driver
