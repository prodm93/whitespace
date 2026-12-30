"""A bounded copy of one owner's entities and active links, as they are at one fixed time."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from neo4j import Query
from pydantic import BaseModel, ConfigDict

from whitespace.graph.neo4j_client import Neo4jClient
from whitespace.retrieval_errors import GroupingFailed, ProjectionLimitError
from whitespace.tools.graph._council_queries import ACTIVE_LINKS_CYPHER, ENTITIES_CYPHER
from whitespace.tools.graph._strict_reads import READ_SECONDS, foreign_record, read_errors

_VERSION = "1 graphiti-core 1.0.1 label_propagation"


@dataclass(frozen=True, slots=True)
class ProjectionLimits:
    """The largest graph that is grouped. A graph at a limit is still accepted."""

    entities: int = 10_000
    links: int = 50_000
    encoded_bytes: int = 16_777_216


class _Row(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ProjectedEntity(_Row):
    uuid: str
    name: str


class ProjectedLink(_Row):
    """A directed fact. Its times are text, and empty when they are not known."""

    uuid: str
    relation: str
    source: str
    target: str
    fact: str
    episodes: tuple[str, ...]
    valid_at: str
    invalid_at: str
    expired_at: str
    created_at: str


class Projection(_Row):
    """The entities and links in the order of their IDs."""

    owner: str
    as_of: str
    entities: tuple[ProjectedEntity, ...]
    links: tuple[ProjectedLink, ...]

    def neighbours(self) -> dict[str, dict[str, int]]:
        """For each entity, its neighbours and the number of links to each, in either direction."""
        weights: dict[str, Counter[str]] = {entity.uuid: Counter() for entity in self.entities}
        for link in {link.uuid: link for link in self.links}.values():
            if link.source not in weights or link.target not in weights:
                raise GroupingFailed("input_changed")
            weights[link.source][link.target] += 1
            weights[link.target][link.source] += 1
        return {uuid: dict(sorted(counts.items())) for uuid, counts in weights.items()}

    def fingerprint(self) -> str:
        """The same text for the same owner, time, records, weights and way of grouping."""
        body = [_VERSION, self.model_dump(mode="json"), self.neighbours()]
        text = json.dumps(body, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def read_projection(
    neo4j: Neo4jClient, group_id: str, as_of: str, limits: ProjectionLimits
) -> Projection:
    """Read the owner's graph as it is at ``as_of``, or stop at the first row over a limit."""
    entities: list[ProjectedEntity] = []
    links: list[ProjectedLink] = []
    left = limits.encoded_bytes

    def count(row: dict[str, Any], admitted: int, most: int) -> None:
        nonlocal left
        left -= len(json.dumps(row, ensure_ascii=False).encode("utf-8"))
        if admitted >= most or left < 0:
            raise ProjectionLimitError("The graph is too large to be grouped")

    def add_entity(row: dict[str, Any]) -> None:
        count(row, len(entities), limits.entities)
        entities.append(ProjectedEntity(**row))

    def add_link(row: dict[str, Any]) -> None:
        count(row, len(links), limits.links)
        if (row.pop("source_group"), row.pop("target_group")) != (group_id, group_id):
            raise foreign_record()
        links.append(ProjectedLink(**row))

    owner = {"group_id": group_id}
    await _stream(neo4j, ENTITIES_CYPHER, add_entity, **owner, limit=limits.entities + 1)
    await _stream(
        neo4j, ACTIVE_LINKS_CYPHER, add_link, **owner, as_of=as_of, limit=limits.links + 1
    )
    return Projection(owner=group_id, as_of=as_of, entities=tuple(entities), links=tuple(links))


async def _stream(
    neo4j: Neo4jClient, query: str, add: Callable[[dict[str, Any]], None], **params: Any
) -> None:
    """Pass each row to ``add`` as it arrives, so an error in it ends the read."""
    driver = neo4j.driver
    with read_errors("Graph copy"):
        async with driver.session(database=neo4j.database) as session:
            records = await session.run(Query(query, timeout=READ_SECONDS), **params)
            async for record in records:
                add(record.data())
