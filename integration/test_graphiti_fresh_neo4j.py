"""The product's graph client on a real, empty Neo4j; only the model services are stand-ins."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path
from typing import Any

import pytest
from _stand_in_models import StandInEmbedder, StandInLLM, StandInReranker
from conftest import Neo4jServer

from whitespace.agents._council_explorer import build_explorer
from whitespace.agents._graph_actions import GraphActions
from whitespace.agents.graph_agent import GraphAgent
from whitespace.config import Config
from whitespace.graph import graphiti_client as module
from whitespace.graph.graphiti_client import GraphitiClient
from whitespace.graph.neo4j_client import Neo4jClient
from whitespace.retrieval_errors import RetrievalOwnershipError
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.schemas.patent import NormalisedDocument
from whitespace.tools.document_loader import DocumentLoader
from whitespace.tools.graph._communities import CommunityIndex
from whitespace.tools.graph_tools import GraphTools


@dataclass
class Product:
    """The two graph clients of the application, connected to the test server."""

    server: Neo4jServer
    neo4j: Neo4jClient
    graphiti: GraphitiClient
    group: str = field(default_factory=lambda: f"tenant-{uuid.uuid4().hex[:12]}")

    @property
    def tools(self) -> GraphTools:
        return GraphTools(self.graphiti, self.neo4j)

    @property
    def model(self) -> StandInLLM:
        client = self.graphiti.graphiti.llm_client
        assert isinstance(client, StandInLLM)
        return client

    def agent(self, *, group: str | None = None, bulk: int = 0) -> GraphAgent:
        config = _config(self.server, group or self.group, bulk)
        return GraphAgent(config, self.graphiti, DocumentLoader(), self.tools.episodes)

    async def rows(self, query: str, **params: Any) -> list[dict[str, Any]]:
        params.setdefault("group", self.group)
        result = await self.neo4j.driver.execute_query(query, params)
        return [record.data() for record in result.records]

    async def episodes(self) -> list[dict[str, Any]]:
        return await self.rows(
            "MATCH (e:Episodic {group_id: $group}) OPTIONAL MATCH (e)-[m:MENTIONS]->(n:Entity) "
            "RETURN e.uuid AS uuid, e.name AS name, e.ws_item_key AS key, "
            "e.content AS content, count(m) AS links ORDER BY name"
        )


def _config(server: Neo4jServer, group: str, bulk: int = 0) -> Config:
    return Config(
        _env_file=None,  # type: ignore[call-arg]
        openrouter_api_key="not-used",
        neo4j_uri=server.uri,
        neo4j_username=server.username,
        neo4j_password=server.password,
        graphiti_namespace=group,
        graph_build_bulk_size=bulk,
    )


@asynccontextmanager
async def _open(server: Neo4jServer, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Product]:
    monkeypatch.setattr(module, "OpenAIClient", StandInLLM)
    monkeypatch.setattr(module, "OpenAIEmbedder", StandInEmbedder)
    monkeypatch.setattr(module, "OpenAIRerankerClient", StandInReranker)
    config = _config(server, "unused")
    async with Neo4jClient(config) as neo4j, GraphitiClient(config, neo4j) as graphiti:
        await graphiti.ensure_indices_and_constraints()
        yield Product(server, neo4j, graphiti)


@pytest.fixture
async def product(
    neo4j_server: Neo4jServer, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Product]:
    async with _open(neo4j_server, monkeypatch) as opened:
        yield opened


def _document(title: str, *facts: str) -> NormalisedDocument:
    return NormalisedDocument(
        title=title, content="\n".join(facts), source_type="web", source_name=title
    )


_COOLING = _document(
    "Cooling study",
    "Thermal Interface | LIMITS | Battery Pack | Thermal Interface limits Battery Pack cooling.",
)
_FILLER = _document(
    "Filler study",
    "Ceramic Filler | IMPROVES | Thermal Interface | Ceramic Filler improves Thermal Interface.",
)
_NO_TYPES = OntologyDefinition()


async def test_the_versions_indexes_and_constraint_are_the_expected_ones(product: Product) -> None:
    assert version("graphiti-core") == "1.0.1"

    await product.rows("CALL db.awaitIndexes(60)")
    states = {row["state"] for row in await product.rows("SHOW INDEXES YIELD state")}
    constraints = await product.rows("SHOW CONSTRAINTS YIELD name")

    assert states == {"ONLINE"}
    assert "episodic_ws_item_key" in {row["name"] for row in constraints}


@pytest.mark.parametrize("bulk", [0, 2], ids=["single", "bulk"])
async def test_a_repeated_build_keeps_one_linked_copy_of_each_document(
    product: Product, bulk: int
) -> None:
    documents = [_COOLING, _FILLER]
    agent = product.agent(bulk=bulk)

    first = await agent.run([], _NO_TYPES, documents, run_id="run-1")
    second = await agent.run([], _NO_TYPES, documents, run_id="run-1")

    assert (first.documents_processed, second.documents_processed) == (2, 2)
    episodes = await product.episodes()
    assert [(e["name"].split(" #ws:")[0], e["links"]) for e in episodes] == [
        ("Cooling study", 2),
        ("Filler study", 2),
    ]
    names = await product.rows("MATCH (n:Entity {group_id: $group}) RETURN n.name AS name")
    assert sorted(row["name"] for row in names) == [
        "Battery Pack",
        "Ceramic Filler",
        "Thermal Interface",
    ]
    facts = await product.rows(
        "MATCH (s:Entity {group_id: $group})-[r:RELATES_TO]->(t:Entity {group_id: $group}) "
        "RETURN s.name AS source, r.name AS relation, t.name AS target, r.episodes AS episodes"
    )
    by_name = {e["name"].split(" #ws:")[0]: e["uuid"] for e in episodes}
    assert sorted((f["source"], f["relation"], f["target"]) for f in facts) == [
        ("Ceramic Filler", "IMPROVES", "Thermal Interface"),
        ("Thermal Interface", "LIMITS", "Battery Pack"),
    ]
    assert {f["relation"]: f["episodes"] for f in facts} == {
        "IMPROVES": [by_name["Filler study"]],
        "LIMITS": [by_name["Cooling study"]],
    }


async def test_two_writers_of_one_item_leave_one_linked_episode(product: Product) -> None:
    writers = [product.agent().run([], _NO_TYPES, [_COOLING], run_id="race") for _ in range(2)]

    results = await asyncio.gather(*writers)

    assert [result.documents_failed for result in results] == [0, 0]
    (episode,) = await product.episodes()
    assert episode["links"] == 2
    assert episode["key"].startswith(f"{product.group}:")


async def test_an_interrupted_writer_and_its_repeat_leave_one_episode(product: Product) -> None:
    product.model.hold = asyncio.Event()
    held = asyncio.create_task(product.agent().run([], _NO_TYPES, [_COOLING], run_id="held"))
    await asyncio.wait_for(product.model.held.wait(), 20)
    held.cancel()
    with pytest.raises(asyncio.CancelledError):
        await held
    product.model.hold = None

    again = await product.agent().run([], _NO_TYPES, [_COOLING], run_id="held")

    assert again.documents_processed == 1
    assert [episode["links"] for episode in await product.episodes()] == [2]


async def test_a_partly_failed_build_adds_only_what_is_missing(product: Product) -> None:
    documents = [_COOLING, _FILLER]
    product.model.fail_on = "Ceramic Filler"
    first = await product.agent().run([], _NO_TYPES, documents, run_id="partial")
    kept = await product.episodes()
    product.model.fail_on = None

    second = await product.agent().run([], _NO_TYPES, documents, run_id="partial")

    assert (first.documents_processed, first.failed_files) == (1, ["Filler study"])
    assert (second.documents_processed, second.documents_failed) == (2, 0)
    after = await product.episodes()
    assert len(after) == 2
    assert kept[0]["uuid"] in {episode["uuid"] for episode in after}


async def test_episode_metadata_is_kept_beside_the_item_key(product: Product) -> None:
    await product.agent().run([], _NO_TYPES, [_COOLING], run_id="metadata")
    (saved,) = await product.episodes()
    driver = product.graphiti.graphiti.driver
    node = await driver.episode_node_ops.get_by_uuid(driver, saved["uuid"], product.group)
    node.episode_metadata = {"page": 4}

    await driver.episode_node_ops.save(driver, node)

    (after,) = await product.episodes()
    read = await driver.episode_node_ops.get_by_uuid(driver, saved["uuid"], product.group)
    assert read.episode_metadata == {"page": 4}
    assert after["key"] == saved["key"]


async def _evidence(tools: GraphTools, group: str) -> dict[str, Any]:
    """What one tenant reads for one question: entities, facts, and their original sources."""
    question = "Thermal Interface cooling"
    facts = await tools.edges.search_facts(question, group, limit=5)
    sources = {uuid for fact in facts for uuid in fact.properties["episodes"]}
    texts = await tools.episodes.read_sources(sorted(sources), group, chars=500)
    ends = sorted({end for fact in facts for end in (fact.source_id, fact.target_id)})
    return {
        "entities": sorted(node.name for node in await tools.nodes.search_nodes(question, group)),
        "facts": sorted(fact.properties["fact"] for fact in facts),
        "ends": sorted((await tools.nodes.read_names(ends, group)).values()),
        "sources": sorted((text.name, text.excerpt) for text in texts.values()),
    }


async def test_evidence_stays_with_its_tenant_and_survives_a_restart(
    neo4j_server: Neo4jServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    theirs = _document(
        "Their secret study",
        "Thermal Interface | LIMITS | Secret Reactor | Thermal Interface limits Secret Reactor.",
    )
    other = f"tenant-{uuid.uuid4().hex[:12]}"
    async with _open(neo4j_server, monkeypatch) as first:
        mine = first.group
        await first.agent().run([], _NO_TYPES, [_COOLING], run_id="a")
        await first.agent(group=other, bulk=2).run([], _NO_TYPES, [theirs, _FILLER], run_id="b")
        before = await _evidence(first.tools, mine)
        foreign = await first.rows(
            "MATCH (e:Episodic {group_id: $group}) RETURN e.uuid AS uuid", group=other
        )
        stolen = await first.tools.episodes.read_sources(
            [row["uuid"] for row in foreign], mine, chars=500
        )
        theirs_seen = await _evidence(first.tools, other)

    async with _open(neo4j_server, monkeypatch) as second:
        after = await _evidence(second.tools, mine)

    assert before == {
        "entities": ["Battery Pack", "Thermal Interface"],
        "facts": ["Thermal Interface limits Battery Pack cooling."],
        "ends": ["Battery Pack", "Thermal Interface"],
        "sources": [("Cooling study", f"Cooling study\n\n{_COOLING.content}")],
    }
    assert after == before
    assert stolen == {}
    assert "Thermal Interface limits Secret Reactor." in theirs_seen["facts"]


async def test_documents_are_found_by_their_text_in_one_tenant_only(product: Product) -> None:
    other = f"tenant-{uuid.uuid4().hex[:12]}"
    await product.agent().run([], _NO_TYPES, [_COOLING], run_id="a")
    await product.agent(group=other).run([], _NO_TYPES, [_COOLING], run_id="b")

    found = await product.graphiti.graphiti.search(
        "cooling", group_ids=[product.group], scope="episodes", limit=5
    )

    assert [episode.group_id for episode in found.episodes] == [product.group]
    assert found.episodes[0].content.startswith("Cooling study")


async def test_a_file_is_read_and_saved_with_its_name(product: Product, tmp_path: Path) -> None:
    file = tmp_path / "notes.txt"
    file.write_text(_COOLING.content)

    result = await product.agent().run([str(file)], _NO_TYPES, run_id="file")

    assert result.documents_processed == 1
    (episode,) = await product.episodes()
    assert (episode["name"].split(" #ws:")[0], episode["links"]) == ("notes.txt", 2)


_SECRET = _document(
    "Their secret study",
    "Thermal Interface | LIMITS | Secret Reactor | Thermal Interface limits Secret Reactor.",
)


async def _two_tenants(product: Product) -> Config:
    """My two linked studies and another tenant's study about an entity of the same name."""
    other = f"tenant-{uuid.uuid4().hex[:12]}"
    await product.agent().run([], _NO_TYPES, [_COOLING, _FILLER], run_id="mine")
    await product.agent(group=other).run([], _NO_TYPES, [_SECRET], run_id="theirs")
    return _config(product.server, product.group)


def _handle(text: str, kind: str, near: str) -> str:
    line = next(line for line in text.splitlines() if near in line and f"{kind}_" in line)
    found = re.search(rf"{kind}_[0-9a-f]{{6}}_\d+", line)
    assert found is not None
    return found.group()


async def test_a_council_member_walks_from_an_entity_to_its_source(product: Product) -> None:
    actions = GraphActions(await _two_tenants(product), product.tools, code="G1")

    listed = await actions.dispatch("list_entities", {"query": "Thermal Interface"})
    center = _handle(listed, "entity", "Thermal Interface")
    searched = await actions.dispatch("search_graph", {"query": "cooling", "center": center})
    inspected = await actions.dispatch("inspect_entity", {"entity": center})
    named = await actions.dispatch("inspect_entity", {"entity_name": "ceramic"})
    found = await actions.dispatch("search_episodes", {"query": "filler"})
    read = await actions.dispatch("read_episode", {"source": _handle(found, "source", "Filler")})

    assert "Thermal Interface limits Battery Pack cooling." in searched
    assert "Thermal Interface limits Battery Pack cooling." in inspected
    assert "Ceramic Filler improves Thermal Interface." in inspected
    assert "Ceramic Filler improves Thermal Interface." in named
    assert "Filler study" in found and "Ceramic Filler | IMPROVES" in read
    assert "Secret" not in "".join([listed, searched, inspected, named, found, read])
    evidence = actions.close("finished")
    assert [note.status for note in evidence.actions] == ["ok"] * 6
    assert {item.record.content for item in evidence.records} == {
        "Thermal Interface limits Battery Pack cooling.",
        "Ceramic Filler improves Thermal Interface.",
    }


class _Writer:
    """Explains a group with the first fact that it is given."""

    async def call(self, **_values: Any) -> dict[str, Any]:
        text = json.dumps({"name": "Cooling path", "summary": "Heat is limited.", "facts": ["F1"]})
        return {"content": text}


async def test_a_council_groups_its_own_graph_in_a_separate_process(product: Product) -> None:
    config = await _two_tenants(product)
    explorer = build_explorer(config, product.tools, _Writer())  # type: ignore[arg-type]

    exploration = await explorer.in_memory("gap", "job-1", "gap")
    async with exploration.sessions(["G1"]) as sessions:
        actions = sessions["G1"].actions
        found = await actions.dispatch("search_communities", {"query": "ceramic"})
        group = _handle(found, "community", "community")
        described = await actions.dispatch("describe_community", {"community": group})

    assert isinstance(exploration.communities, CommunityIndex)
    assert len(exploration.communities) == 1
    assert "Battery Pack" in found and "Ceramic Filler" in found
    assert "Cooling path" in described
    assert "Secret" not in found + described


_AS_OF = "2026-06-01T00:00:00+00:00"
_PAST, _FUTURE = "2026-01-01T00:00:00Z", "2026-12-01T00:00:00Z"


async def _draw(product: Product, *links: dict[str, Any], group: str = "") -> None:
    await product.rows(
        "UNWIND $links AS l "
        "MERGE (a:Entity {uuid: l.from, group_id: $group}) SET a.name = l.from "
        "MERGE (b:Entity {uuid: l.to, group_id: $far}) SET b.name = l.to "
        "CREATE (a)-[r:RELATES_TO {uuid: l.uuid, group_id: $group, fact: l.uuid}]->(b) "
        "SET r.valid_at = datetime(l.valid), r.invalid_at = datetime(l.invalid), "
        "r.expired_at = datetime(l.expired)",
        links=[{"valid": None, "invalid": None, "expired": None, **link} for link in links],
        far=group or product.group,
    )


async def test_only_the_links_that_hold_at_the_chosen_time_are_grouped(product: Product) -> None:
    ends = {"from": f"{product.group}-a", "to": f"{product.group}-b"}
    await _draw(
        product,
        {"uuid": "always", **ends},
        {"uuid": "started", "valid": _PAST, **ends},
        {"uuid": "ends-later", "valid": _PAST, "invalid": _FUTURE, "expired": _FUTURE, **ends},
        {"uuid": "at-that-moment", "valid": _AS_OF, **ends},
        {"uuid": "not-yet", "valid": _FUTURE, **ends},
        {"uuid": "over", "invalid": _PAST, **ends},
        {"uuid": "ended-at-that-moment", "invalid": _AS_OF, **ends},
        {"uuid": "replaced", "expired": _PAST, **ends},
        {"uuid": "to-itself", "from": ends["from"], "to": ends["from"]},
    )

    projection = await product.tools.read_projection(product.group, _AS_OF)

    assert [link.uuid for link in projection.links] == [
        "always",
        "at-that-moment",
        "ends-later",
        "started",
    ]
    assert [entity.uuid for entity in projection.entities] == sorted(ends.values())


async def test_a_link_into_another_tenant_stops_the_grouping(product: Product) -> None:
    ends = {"from": f"{product.group}-a", "to": f"{product.group}-far"}
    await _draw(product, {"uuid": "stray", **ends}, group="tenant-far")

    with pytest.raises(RetrievalOwnershipError):
        await product.tools.read_projection(product.group, _AS_OF)
