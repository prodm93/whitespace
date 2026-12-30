"""Episode queries over Neo4j, each scoped to one group.

Source ``Episodic`` nodes hold the original text Graphiti ingested via
``add_episode``. Pulling them back per surfaced edge lets the generator
ground specific phrasing in the corpus. The graph build reads which of its
items are in the graph by their tags, and deletes the bare nodes of a bulk
add that was cut.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, NotRequired, TypedDict

from neo4j import AsyncManagedTransaction

from whitespace.agents._graph_items import untagged_name
from whitespace.graph.neo4j_client import Neo4jClient
from whitespace.tools.graph._episode_cleanup_queries import (
    DELETE_EPISODES_CYPHER,
    DELETE_UNLINKED_CYPHER,
    LOCK_MEMBERS_CYPHER,
    TAGGED_CYPHER,
)
from whitespace.tools.graph._strict_reads import read_rows

logger = logging.getLogger(__name__)


_FETCH_EPISODE_CHUNKS_CYPHER = """
MATCH (e:Episodic)
WHERE e.uuid IN $uuids AND e.group_id = $group_id
RETURN e.uuid AS uuid, e.name AS name, e.content AS content,
       toString(e.created_at) AS created_at,
       e.source_description AS source_description
"""

_READ_SOURCES_CYPHER = """
MATCH (e:Episodic)
WHERE e.uuid IN $uuids AND e.group_id = $group_id
RETURN e.uuid AS uuid, e.name AS name, left(e.content, $chars) AS excerpt,
       size(e.content) > $chars AS clipped,
       toString(coalesce(e.valid_at, e.created_at)) AS date
"""


@dataclass(frozen=True, slots=True)
class SourceText:
    """The start of an original source; ``clipped`` when the source is longer."""

    name: str
    excerpt: str
    clipped: bool
    date: str


def source_text(name: str, content: str, date: datetime | None, *, chars: int) -> SourceText:
    """The first ``chars`` characters of a source that is already loaded."""
    return SourceText(
        name=untagged_name(name),
        excerpt=content[:chars],
        clipped=len(content) > chars,
        date=date.isoformat() if date else "",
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

    async def read_sources(
        self, episode_uuids: list[str], group_id: str, *, chars: int
    ) -> dict[str, SourceText]:
        """The first ``chars`` characters of the group's sources; a failure is raised."""
        rows = await read_rows(
            self._neo4j,
            "Source read",
            _READ_SOURCES_CYPHER,
            uuids=sorted(set(episode_uuids)),
            group_id=group_id,
            chars=chars,
        )
        return {
            row["uuid"]: SourceText(
                name=untagged_name(row.get("name") or ""),
                excerpt=row.get("excerpt") or "",
                clipped=bool(row.get("clipped")),
                date=row.get("date") or "",
            )
            for row in rows
            if row.get("uuid")
        }

    async def tagged(self, group_id: str, tags: list[str]) -> list[TaggedEpisode]:
        """The episodes of the group whose names carry one of ``tags``. Errors are raised."""
        if not tags:
            return []
        rows = await self._rows(TAGGED_CYPHER, group_id=group_id, tags=list(tags))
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
                locks = await tx.run(LOCK_MEMBERS_CYPHER, **params)
                members = await locks.single(strict=True)
                result = await tx.run(DELETE_UNLINKED_CYPHER, locked=members["locked"], **params)
            else:
                result = await tx.run(DELETE_EPISODES_CYPHER, **params)
            row = await result.single()
            return int(row["deleted"]) if row else 0

        async with self._neo4j.driver.session(database=self._neo4j.database) as session:
            return await session.execute_write(delete)

    async def _rows(self, query: str, **params: Any) -> list[dict[str, Any]]:
        async with self._neo4j.driver.session(database=self._neo4j.database) as session:
            records = await session.run(query, **params)
            return [record.data() async for record in records]
