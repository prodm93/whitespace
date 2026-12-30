"""A real Graphiti over the product's Neo4j driver, with stand-ins for database and models."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AsyncExitStack
from contextvars import ContextVar
from typing import Any
from unittest.mock import patch

from _graph_build_fakes import Graph
from graphiti_core import Graphiti
from graphiti_core.cross_encoder.client import CrossEncoderClient
from graphiti_core.embedder.client import EmbedderClient
from graphiti_core.llm_client.client import LLMClient
from graphiti_core.llm_client.config import LLMConfig

from whitespace.graph._idempotent_driver import IdempotentNeo4jDriver
from whitespace.graph._llm_runtime import make_runtime

driver_lifetime: ContextVar[AsyncExitStack | None] = ContextVar("driver_lifetime", default=None)


async def _close_driver(driver: IdempotentNeo4jDriver) -> None:
    """Let the index queries finish before the driver retrieves the task's result."""
    if driver._init_task is not None and not driver._init_task.done():
        await asyncio.wait({driver._init_task})
    await driver.close()


class RecordingNeo4j:
    """A Neo4j connection that finds nothing and passes each query to ``on_query``."""

    def __init__(self, on_query: Callable[[str, dict[str, Any]], None]) -> None:
        self._on_query = on_query

    async def execute_query(
        self, cypher: str, /, parameters_: dict[str, Any] | None = None, **params: Any
    ) -> Any:
        self._on_query(cypher, {**(parameters_ or {}), **params})
        return [], None, None

    def session(self, **_kw: Any) -> RecordingNeo4j:
        return self

    async def run(self, cypher: str, /, **params: Any) -> None:
        self._on_query(cypher, params)

    async def execute_write(self, func: Any, *args: Any, **kwargs: Any) -> Any:
        return await func(self, *args, **kwargs)

    async def __aenter__(self) -> RecordingNeo4j:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def close(self) -> None:
        return None


def driver_over(client: Any) -> IdempotentNeo4jDriver:
    """The product's driver with its own operations, on ``client`` in place of a connection."""
    with patch("graphiti_core.driver.neo4j_driver.AsyncGraphDatabase.driver", return_value=client):
        driver = IdempotentNeo4jDriver(uri="bolt://localhost:7687", user="neo4j", password="pw")
    if stack := driver_lifetime.get():
        stack.push_async_callback(_close_driver, driver)
    return driver


class FakeEmbedder(EmbedderClient):
    async def create(self, input_data: Any) -> list[float]:
        return [0.1, 0.2]

    async def create_batch(self, input_data_list: list[str]) -> list[list[float]]:
        return [[0.1, 0.2] for _ in input_data_list]


class FakeReranker(CrossEncoderClient):
    async def rank(self, query: str, passages: list[str]) -> list[tuple[str, float]]:
        return [(p, 1.0) for p in passages]


class FakeLLM(LLMClient):
    """Finds no entity and no fact in any text."""

    def __init__(self) -> None:
        super().__init__(LLMConfig(api_key="test", model="test"))

    async def _generate_response(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
        return {"extracted_entities": [], "edges": [], "summary": ""}


def graphiti_over(client: Any) -> Graphiti:
    """A real Graphiti on ``client``, with stand-ins only for the three model services."""
    return Graphiti(
        graph_driver=driver_over(client),
        llm_runtime=make_runtime(FakeLLM(), "medium", "small"),
        embedder=FakeEmbedder(),
        cross_encoder=FakeReranker(),
    )


def real_graphiti(graph: Graph) -> tuple[Graphiti, list[str]]:
    """A real Graphiti that writes its episodes to ``graph``, and the names it has saved."""
    saved: dict[str, str] = {}

    def on_query(query: str, params: dict[str, Any]) -> None:
        if "MERGE (n:Episodic" not in query:
            return
        for episode in params.get("episodes", [params]):
            if episode["uuid"] not in saved:
                saved[episode["uuid"]] = episode["name"]
                names.append(episode["name"])
                graph.write(episode["name"], linked=True)

    names: list[str] = []
    return graphiti_over(RecordingNeo4j(on_query)), names
