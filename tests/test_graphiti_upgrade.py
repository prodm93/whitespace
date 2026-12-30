"""Graphiti prompt routing for local and hosted clients."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import get_args

import pytest
from _bedrock_fakes import StandInBedrock
from _graphiti_fakes import CloseRecorder
from _graphiti_services_helpers import install_bedrock_fakes, saas_client
from _real_graphiti_helpers import RecordingNeo4j
from graphiti_core import Graphiti
from graphiti_core.prompts.names import PromptName

from whitespace.config import Config
from whitespace.graph import graphiti_client as module
from whitespace.graph.graphiti_client import GraphitiClient

_SHORT_PROMPTS = {
    "extract_nodes.extract_attributes",
    "extract_nodes.extract_summaries_batch",
    "extract_nodes.extract_entity_summaries_from_episodes",
    "extract_edges.extract_attributes",
    "extract_edges.extract_timestamps",
    "extract_edges.extract_timestamps_batch",
    "dedupe_edges.resolve_edge",
}


@pytest.fixture
def connection(monkeypatch: pytest.MonkeyPatch) -> RecordingNeo4j:
    statements = RecordingNeo4j(lambda _cypher, _params: None)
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
    connection: RecordingNeo4j,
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
    connection: RecordingNeo4j, monkeypatch: pytest.MonkeyPatch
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
