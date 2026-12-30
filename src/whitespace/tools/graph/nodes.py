"""Node queries over Graphiti + Neo4j.

Pure I/O. ``search_nodes`` delegates to Graphiti's hybrid node search.
``find_entity_by_name`` does a case-insensitive substring match against
``Entity.name``. ``fetch_node_names`` resolves UUID batches to display names;
``read_names`` does the same for the councils. It, ``search_entities``,
``match_entity`` and ``search_sources`` raise on a failure.
"""

from __future__ import annotations

import logging
from typing import Any

from whitespace.domain import Node
from whitespace.graph.graphiti_client import GraphitiClient
from whitespace.graph.neo4j_client import Neo4jClient
from whitespace.tools.graph._council_queries import MATCH_ENTITY_CYPHER
from whitespace.tools.graph._strict_reads import foreign_record, read_errors, read_rows
from whitespace.tools.graph.episodes import SourceText, source_text

logger = logging.getLogger(__name__)


_FETCH_NODE_NAMES_CYPHER = """
MATCH (n:Entity)
WHERE n.uuid IN $uuids AND n.group_id = $group_id
RETURN n.uuid AS uuid, n.name AS name
"""

_FIND_ENTITY_BY_NAME_CYPHER = """
MATCH (n:Entity)
WHERE n.group_id = $group_id
  AND toLower(n.name) CONTAINS toLower($entity_name)
RETURN n.uuid AS uuid, n.name AS name
ORDER BY size(n.name) ASC
LIMIT $limit
"""


class GraphNodeTools:
    """Node-side reads against the knowledge graph."""

    def __init__(self, graphiti: GraphitiClient, neo4j: Neo4jClient) -> None:
        self._graphiti = graphiti
        self._neo4j = neo4j

    async def search_nodes(
        self,
        query: str,
        group_id: str,
        limit: int = 10,
    ) -> list[Node]:
        """Hybrid search for entity nodes within ``group_id``."""
        try:
            results = await self._graphiti.graphiti.search(
                query=query,
                group_ids=[group_id],
                scope="nodes",
                limit=limit,
            )
        except Exception:
            logger.exception("search_nodes failed for query=%r group=%s", query, group_id)
            return []
        return [_node(entity) for entity in results.nodes]

    async def find_entity_by_name(
        self,
        entity_name: str,
        group_id: str,
        limit: int = 5,
    ) -> list[Node]:
        """Find entity nodes by case-insensitive substring match on ``name``."""
        if not entity_name.strip():
            return []
        try:
            async with self._neo4j.driver.session(database=self._neo4j.database) as session:
                records = await session.run(
                    _FIND_ENTITY_BY_NAME_CYPHER,
                    entity_name=entity_name,
                    group_id=group_id,
                    limit=limit,
                )
                rows = [record.data() async for record in records]
        except Exception:
            logger.exception(
                "find_entity_by_name failed for entity=%r group=%s",
                entity_name,
                group_id,
            )
            return []

        return [
            Node(
                id=row["uuid"],
                labels=("Entity",),
                name=row.get("name") or "",
                properties={},
            )
            for row in rows
            if row.get("uuid")
        ]

    async def fetch_node_names(
        self,
        uuids: list[str],
        group_id: str,
    ) -> dict[str, str]:
        """Resolve a batch of entity UUIDs to their ``name`` properties."""
        if not uuids:
            return {}
        try:
            async with self._neo4j.driver.session(database=self._neo4j.database) as session:
                records = await session.run(
                    _FETCH_NODE_NAMES_CYPHER,
                    uuids=list(set(uuids)),
                    group_id=group_id,
                )
                rows = [record.data() async for record in records]
        except Exception:
            logger.exception(
                "fetch_node_names failed for %d uuids in group=%s",
                len(uuids),
                group_id,
            )
            return {}
        return {row["uuid"]: row.get("name") or "" for row in rows if row.get("uuid")}

    async def read_names(self, uuids: list[str], group_id: str) -> dict[str, str]:
        """The names of those entities that are in the group; a failure is raised."""
        rows = await read_rows(
            self._neo4j,
            "Entity name read",
            _FETCH_NODE_NAMES_CYPHER,
            uuids=sorted(set(uuids)),
            group_id=group_id,
        )
        return {row["uuid"]: row.get("name") or "" for row in rows if row.get("uuid")}

    async def search_entities(self, query: str, group_id: str, *, limit: int) -> list[Node]:
        """Hybrid search for the entities of one group, best first; a failure is raised."""
        with read_errors("Entity search", failures=(Exception,)):
            results = await self._graphiti.graphiti.search(
                query=query, group_ids=[group_id], scope="nodes", limit=limit
            )
        entities = results.nodes[:limit]
        if any(entity.group_id != group_id for entity in entities):
            raise foreign_record()
        return [_node(entity) for entity in entities]

    async def match_entity(self, entity_name: str, group_id: str) -> tuple[Node, bool] | None:
        """The entity with the shortest name that contains ``entity_name``, and whether other
        names contain it too; a failure is raised."""
        rows = await read_rows(
            self._neo4j,
            "Entity name search",
            MATCH_ENTITY_CYPHER,
            entity_name=entity_name,
            group_id=group_id,
        )
        if not rows:
            return None
        first = Node(id=rows[0]["uuid"], labels=("Entity",), name=rows[0].get("name") or "")
        return first, len(rows) > 1

    async def search_sources(
        self, query: str, group_id: str, *, limit: int, chars: int
    ) -> list[tuple[str, SourceText]]:
        """The group's original sources that hold the words of ``query``, best first, each with
        its first ``chars`` characters; a failure is raised."""
        with read_errors("Source search", failures=(Exception,)):
            results = await self._graphiti.graphiti.search(
                query=query, group_ids=[group_id], scope="episodes", limit=limit
            )
        episodes = results.episodes[:limit]
        if any(episode.group_id != group_id for episode in episodes):
            raise foreign_record()
        return [
            (
                episode.uuid,
                source_text(episode.name, episode.content, episode.valid_at, chars=chars),
            )
            for episode in episodes
        ]


def _node(entity: Any) -> Node:
    return Node(
        id=entity.uuid,
        labels=tuple(entity.labels or ()),
        name=entity.name,
        properties={
            "summary": getattr(entity, "summary", "") or "",
            **dict(getattr(entity, "attributes", {}) or {}),
        },
    )
