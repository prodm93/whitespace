"""What Graphiti 1.0 must keep doing for this product: models, episode writes and Q&A search."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, get_args

import pytest
from _bedrock_fakes import StandInBedrock
from _council_read_fakes import edge_row
from _graphiti_fakes import CloseRecorder
from _graphiti_services_helpers import install_bedrock_fakes, saas_client
from _real_graphiti_helpers import RecordingNeo4j, driver_over, graphiti_over
from graphiti_core import Graphiti
from graphiti_core.driver.driver import GraphProvider
from graphiti_core.models.nodes.node_db_queries import (
    get_episode_node_save_bulk_query,
    get_episode_node_save_query,
)
from graphiti_core.nodes import EpisodeType, EpisodicNode
from graphiti_core.prompts.names import PromptName
from neo4j.exceptions import ServiceUnavailable

from whitespace.config import Config
from whitespace.graph import graphiti_client as module
from whitespace.graph._idempotent_driver import IdempotentNeo4jDriver, rewrite_episode_write
from whitespace.graph.graphiti_client import GraphitiClient
from whitespace.tools.graph_tools import GraphTools

_SHORT_PROMPTS = {
    "extract_nodes.extract_attributes",
    "extract_nodes.extract_summaries_batch",
    "extract_nodes.extract_entity_summaries_from_episodes",
    "extract_edges.extract_attributes",
    "extract_edges.extract_timestamps",
    "extract_edges.extract_timestamps_batch",
    "dedupe_edges.resolve_edge",
    "classify_entity_subtype.classify",
    "classify_edge_subtype.classify",
}


class Statements(RecordingNeo4j):
    """Keeps every statement with its parameters; reads answer ``rows``."""

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        super().__init__(lambda cypher, params: self.seen.append((cypher, params)))
        self.seen: list[tuple[str, dict[str, Any]]] = []
        self.rows = rows or []
        self.functions: list[Any] = []

    async def execute_query(self, cypher: str, /, *args: Any, **params: Any) -> Any:
        await super().execute_query(cypher, *args, **params)
        return self.rows, None, None

    async def execute_write(self, func: Any, *args: Any, **kwargs: Any) -> Any:
        self.functions.append(func)
        return await super().execute_write(func, *args, **kwargs)

    async def begin_transaction(self) -> Statements:
        return self

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


@pytest.fixture
def connection(monkeypatch: pytest.MonkeyPatch) -> Statements:
    statements = Statements()
    monkeypatch.setattr(
        "graphiti_core.driver.neo4j_driver.AsyncGraphDatabase.driver", lambda **_kw: statements
    )
    return statements


async def _byok(monkeypatch: pytest.MonkeyPatch) -> Graphiti:
    config = Config(_env_file=None, openrouter_api_key="k", graphiti_model="medium-model")  # type: ignore[call-arg]
    client = GraphitiClient(config, neo4j=None)  # type: ignore[arg-type]
    await client.initialise()
    return client.graphiti


async def _saas(monkeypatch: pytest.MonkeyPatch) -> Graphiti:
    driver = module.Neo4jDriver
    install_bedrock_fakes(monkeypatch, CloseRecorder())
    monkeypatch.setattr(module, "Graphiti", Graphiti)
    monkeypatch.setattr(module, "Neo4jDriver", driver)
    client = saas_client()
    await client.initialise()
    return client.graphiti


@pytest.mark.parametrize(
    ("build", "small"), [(_byok, "gpt-6-luna"), (_saas, "small-model")], ids=["byok", "saas"]
)
async def test_each_prompt_goes_to_the_model_it_used_before(
    connection: Statements,
    monkeypatch: pytest.MonkeyPatch,
    build: Callable[[pytest.MonkeyPatch], Awaitable[Graphiti]],
    small: str,
) -> None:
    runtime = (await build(monkeypatch)).llm_runtime

    used = {name: runtime.resolve_model(name).id for name in get_args(PromptName)}

    assert {name for name, model in used.items() if model == small} == _SHORT_PROMPTS
    assert set(used.values()) == {small, "medium-model"}


@pytest.mark.protects("saas-graphiti-calls-stay-in-aws")
async def test_bedrock_receives_the_model_of_each_route(
    connection: Statements, monkeypatch: pytest.MonkeyPatch
) -> None:
    graphiti = await _saas(monkeypatch)
    answer = {"output": {"message": {"content": [{"text": "{}"}]}}, "stopReason": "end_turn"}
    bedrock = StandInBedrock(answer)
    graphiti.llm_runtime.client._client = bedrock  # type: ignore[attr-defined]

    await graphiti.llm_runtime.complete(
        "dedupe_edges.resolve_edge",
        {"existing_edges": [], "new_edge": "a", "edge_invalidation_candidates": []},
    )
    await graphiti.llm_runtime.complete(
        "summarize_nodes.summarize_pair", {"node_summaries": ["a", "b"]}
    )

    assert [sent["modelId"] for _, sent in bedrock.calls] == ["small-model", "medium-model"]


def _properties(query: str) -> dict[str, str]:
    """The properties that a save statement sets, each with the value it reads."""
    written = re.search(r"SET n = \{(.*?)\}", query, re.DOTALL)
    assert written is not None
    pairs = (item.split(":", 1) for item in written.group(1).split(","))
    return {name.strip(): value.strip() for name, value in pairs}


@pytest.mark.parametrize(
    ("upstream", "params", "key"),
    [
        (get_episode_node_save_query, {"name": "n", "group_id": "g"}, "$ws_item_key"),
        (get_episode_node_save_bulk_query, {"episodes": []}, "episode.ws_item_key"),
    ],
)
def test_an_episode_write_sets_every_upstream_property_and_the_item_key(
    upstream: Callable[[GraphProvider], str], params: dict[str, Any], key: str
) -> None:
    query = upstream(GraphProvider.NEO4J)

    rewritten, _, changed = rewrite_episode_write(query, params)

    assert changed
    assert _properties(rewritten) == {**_properties(query), "ws_item_key": key}


async def _save(driver: IdempotentNeo4jDriver, node: EpisodicNode) -> None:
    await driver.episode_node_ops.save(driver, node)


async def _save_bulk(driver: IdempotentNeo4jDriver, node: EpisodicNode) -> None:
    await driver.episode_node_ops.save_bulk(driver, [node])


async def _save_in_transaction(driver: IdempotentNeo4jDriver, node: EpisodicNode) -> None:
    async with driver.transaction() as tx:
        await driver.episode_node_ops.save(driver, node, tx=tx)


async def _save_in_session(driver: IdempotentNeo4jDriver, node: EpisodicNode) -> None:
    from graphiti_core.utils.bulk_utils import add_nodes_and_edges_bulk

    await add_nodes_and_edges_bulk(driver, [node], [], [], [], None)  # type: ignore[arg-type]


@pytest.mark.parametrize("save", [_save, _save_bulk, _save_in_transaction, _save_in_session])
async def test_episode_metadata_reaches_the_database_after_the_constraint(
    save: Callable[[IdempotentNeo4jDriver, EpisodicNode], Awaitable[None]],
) -> None:
    connection = Statements()
    node = EpisodicNode(
        name="doc.txt #ws:0123456789abcdef",
        group_id="tenant",
        source=EpisodeType.text,
        content="text",
        source_description="upload",
        valid_at=datetime(2026, 1, 1, tzinfo=UTC),
        episode_metadata={"page": 4},
    )

    await save(driver_over(connection), node)

    names = [query for query, _ in connection.seen]
    write = next(n for n, query in enumerate(names) if "MERGE (n:Episodic" in query)
    constraint = next(n for n, query in enumerate(names) if "ws_item_key IS UNIQUE" in query)
    params = connection.seen[write][1]
    (row,) = params.get("episodes", [params])
    assert constraint < write
    assert row["episode_metadata"] == '{"page": 4}'
    assert row["ws_item_key"] == "tenant:0123456789abcdef"


async def test_the_time_limit_of_a_write_reaches_the_database() -> None:
    connection = Statements()

    async def write(_tx: Any) -> str:
        return "written"

    assert await driver_over(connection).execute_write(write, timeout=5.0) == "written"

    (function,) = connection.functions
    assert function.timeout == 5.0


def _tools(connection: RecordingNeo4j) -> GraphTools:
    wrapper = SimpleNamespace(graphiti=graphiti_over(connection))
    return GraphTools(wrapper, neo4j=None)  # type: ignore[arg-type]


class Facts(Statements):
    """Two facts; the first starts at a direct neighbour of any centre."""

    async def execute_query(self, cypher: str, /, *args: Any, **params: Any) -> Any:
        found = await super().execute_query(cypher, *args, **params)
        if "1 AS score" in cypher:
            return [{"uuid": "node-1", "score": 1}], None, None
        return found


@pytest.mark.parametrize(
    ("center", "order"), [(None, ["edge-1", "edge-2"]), ("node-2", ["edge-2", "edge-1"])]
)
async def test_a_question_search_ranks_by_distance_only_when_it_has_a_center(
    center: str | None, order: list[str]
) -> None:
    tools = _tools(Facts([edge_row(1), edge_row(2)]))

    edges = await tools.edges.search_edges("q", "u1", 2, center_node_uuid=center)

    assert [edge.id for edge in edges] == order
    assert edges[0].properties["fact"].startswith("fact")


@pytest.mark.protects("graph-search-failure-is-empty")
async def test_a_failed_question_search_is_empty_and_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Down(RecordingNeo4j):
        async def execute_query(self, *_args: Any, **_kw: Any) -> Any:
            raise ServiceUnavailable("down")

    tools = _tools(Down(lambda _cypher, _params: None))

    with caplog.at_level(logging.ERROR):
        found = await tools.edges.search_edges("q", "u1"), await tools.nodes.search_nodes("q", "u1")

    assert found == ([], [])
    assert "search_edges failed" in caplog.text and "search_nodes failed" in caplog.text
