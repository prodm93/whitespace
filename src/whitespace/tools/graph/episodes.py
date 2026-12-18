"""Episode queries over Neo4j, each scoped to one group.

Source ``Episodic`` nodes hold the original text Graphiti ingested via
``add_episode``. Pulling them back per surfaced edge lets the generator
ground specific phrasing in the corpus. The graph build reads which of its
items are in the graph by their tags, and deletes the bare nodes of a bulk
add that was cut.
"""

from __future__ import annotations

import logging
from typing import Any, NotRequired, TypedDict

from neo4j import AsyncManagedTransaction

from whitespace.agents._graph_items import untagged_name
from whitespace.graph.neo4j_client import Neo4jClient

logger = logging.getLogger(__name__)


_FETCH_EPISODE_CHUNKS_CYPHER = """
MATCH (e:Episodic)
WHERE e.uuid IN $uuids AND e.group_id = $group_id
RETURN e.uuid AS uuid, e.name AS name, e.content AS content,
       toString(e.created_at) AS created_at,
       e.source_description AS source_description
"""


_TAGGED_CYPHER = """
MATCH (e:Episodic {group_id: $group_id})
WHERE any(tag IN $tags WHERE e.name ENDS WITH (' #ws:' + tag)
                          OR e.name CONTAINS (' #ws:' + tag + ':'))
RETURN e.uuid AS uuid, e.name AS name,
       COUNT { (e)-[:MENTIONS]->() } > 0 AS linked,
       coalesce(e.ws_bulk_complete, false) AS confirmed
"""

# Resolve all siblings again inside the write, including those missed on earlier pages.
_ATTEMPT_MEMBERS = """
MATCH (candidate:Episodic {group_id: $group_id})
WHERE candidate.uuid IN $uuids
WITH DISTINCT right(candidate.name, size(':00000000')) AS suffix
WHERE suffix STARTS WITH ':'
MATCH (member:Episodic {group_id: $group_id})
WHERE member.name ENDS WITH suffix
  AND any(tag IN $run_tags WHERE member.name ENDS WITH (' #ws:' + tag + suffix))
WITH suffix, member ORDER BY member.uuid
"""

# Acquire all sibling locks before starting a new read of the attempt.
_LOCK_MEMBERS_CYPHER = (
    _ATTEMPT_MEMBERS
    + """
SET member.ws_cleanup_lock = true
REMOVE member.ws_cleanup_lock
RETURN collect(elementId(member)) AS locked
"""
)


_DELETE_UNLINKED_CYPHER = (
    _ATTEMPT_MEMBERS
    + """
WITH suffix, collect(member) AS members
WHERE all(m IN members WHERE elementId(m) IN $locked AND m.uuid IN $uuids)
  AND none(m IN members WHERE coalesce(m.ws_bulk_complete, false)
                           OR EXISTS { (m)--() })
UNWIND members AS e
DELETE e
RETURN count(*) AS deleted
"""
)

_DELETE_EPISODES_CYPHER = (
    _ATTEMPT_MEMBERS
    + """
SET member.ws_bulk_complete = true
WITH count(*) AS confirmed
MATCH (e:Episodic {group_id: $group_id})
WHERE e.uuid IN $uuids
DETACH DELETE e
RETURN count(*) AS deleted
"""
)


class TaggedEpisode(TypedDict):
    uuid: str
    name: str
    linked: bool
    confirmed: NotRequired[bool]


class GraphEpisodeTools:
    """Episode queries of one group. Only needs the Neo4j driver."""

    def __init__(self, neo4j: Neo4jClient) -> None:
        self._neo4j = neo4j

    async def fetch_episode_chunks(
        self,
        episode_uuids: list[str],
        group_id: str,
    ) -> dict[str, dict[str, str]]:
        """Fetch source episode contents by UUID, scoped to ``group_id``."""
        if not episode_uuids:
            return {}
        try:
            async with self._neo4j.driver.session(database=self._neo4j.database) as session:
                records = await session.run(
                    _FETCH_EPISODE_CHUNKS_CYPHER,
                    uuids=list(set(episode_uuids)),
                    group_id=group_id,
                )
                rows = [record.data() async for record in records]
        except Exception:
            logger.exception(
                "fetch_episode_chunks failed for %d uuids in group=%s",
                len(episode_uuids),
                group_id,
            )
            return {}
        out: dict[str, dict[str, str]] = {}
        for row in rows:
            uuid = row.get("uuid")
            if not uuid:
                continue
            out[uuid] = {
                "name": untagged_name(row.get("name") or ""),
                "content": row.get("content") or "",
                "created_at": row.get("created_at") or "",
                "source_description": row.get("source_description") or "",
            }
        return out

    async def tagged(self, group_id: str, tags: list[str]) -> list[TaggedEpisode]:
        """The episodes of the group whose names carry one of ``tags``. Errors are raised."""
        if not tags:
            return []
        rows = await self._rows(_TAGGED_CYPHER, group_id=group_id, tags=list(tags))
        return [
            {
                "uuid": row["uuid"],
                "name": row["name"],
                "linked": bool(row["linked"]),
                "confirmed": bool(row.get("confirmed")),
            }
            for row in rows
        ]

    async def delete_unlinked(self, group_id: str, uuids: list[str], run_tags: list[str]) -> int:
        """Delete only entire bare attempts fully represented in the candidate set."""
        return await self._delete(group_id, uuids, run_tags, unlinked_only=True)

    async def delete_episodes(self, group_id: str, uuids: list[str], run_tags: list[str]) -> int:
        """Confirm siblings and remove duplicate witnesses in the same transaction."""
        return await self._delete(group_id, uuids, run_tags, unlinked_only=False)

    async def _delete(
        self, group_id: str, uuids: list[str], run_tags: list[str], *, unlinked_only: bool
    ) -> int:
        if not uuids:
            return 0

        async def delete(tx: AsyncManagedTransaction) -> int:
            # Retry the membership and link checks in the same transaction as the delete.
            params: dict[str, Any] = dict(group_id=group_id, uuids=uuids, run_tags=run_tags)
            if unlinked_only:
                locks = await tx.run(_LOCK_MEMBERS_CYPHER, **params)
                members = await locks.single(strict=True)
                result = await tx.run(_DELETE_UNLINKED_CYPHER, locked=members["locked"], **params)
            else:
                result = await tx.run(_DELETE_EPISODES_CYPHER, **params)
            row = await result.single()
            return int(row["deleted"]) if row else 0

        async with self._neo4j.driver.session(database=self._neo4j.database) as session:
            return await session.execute_write(delete)

    async def _rows(self, query: str, **params: Any) -> list[dict[str, Any]]:
        async with self._neo4j.driver.session(database=self._neo4j.database) as session:
            records = await session.run(query, **params)
            return [record.data() async for record in records]
