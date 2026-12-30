"""Neo4j Graphiti driver enforcing persistence-boundary uniqueness for single-item episodes."""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any, LiteralString

from graphiti_core.driver.driver import GraphProvider
from graphiti_core.driver.neo4j_driver import Neo4jDriver
from graphiti_core.driver.query_executor import Transaction
from graphiti_core.models.nodes.node_db_queries import (
    get_episode_node_save_bulk_query,
    get_episode_node_save_query,
)
from neo4j.exceptions import Neo4jError

from whitespace.agents._graph_items import single_item_key

logger = logging.getLogger(__name__)

EPISODE_ITEM_KEY_CONSTRAINT: LiteralString = (
    "CREATE CONSTRAINT episodic_ws_item_key IF NOT EXISTS "
    "FOR (n:Episodic) REQUIRE n.ws_item_key IS UNIQUE"
)

_BULK_SAVE_QUERY = get_episode_node_save_bulk_query(GraphProvider.NEO4J)
_SINGLE_SAVE_QUERY = get_episode_node_save_query(GraphProvider.NEO4J)

_IDEMPOTENT_BULK_SAVE_QUERY: LiteralString = """
    UNWIND $episodes AS episode
    MERGE (n:Episodic {uuid: episode.uuid})
    SET n = {uuid: episode.uuid, name: episode.name, group_id: episode.group_id,
    source_description: episode.source_description, source: episode.source,
    content: episode.content, entity_edges: episode.entity_edges,
    episode_metadata: episode.episode_metadata, created_at: episode.created_at,
    valid_at: episode.valid_at, ws_item_key: episode.ws_item_key}
    RETURN n.uuid AS uuid
"""

_IDEMPOTENT_SINGLE_SAVE_QUERY: LiteralString = """
    MERGE (n:Episodic {uuid: $uuid})
    SET n = {uuid: $uuid, name: $name, group_id: $group_id,
    source_description: $source_description, source: $source,
    content: $content, entity_edges: $entity_edges,
    episode_metadata: $episode_metadata, created_at: $created_at,
    valid_at: $valid_at, ws_item_key: $ws_item_key}
    RETURN n.uuid AS uuid
"""


def rewrite_episode_write(query: str, params: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
    """Attach ``ws_item_key`` to Graphiti Neo4j episode writes for DB-level uniqueness."""
    if query == _BULK_SAVE_QUERY and isinstance(params.get("episodes"), list):
        enriched = [
            {
                **ep,
                "ws_item_key": single_item_key(
                    str(ep.get("group_id", "")), str(ep.get("name", ""))
                ),
            }
            for ep in params["episodes"]
        ]
        return _IDEMPOTENT_BULK_SAVE_QUERY, {**params, "episodes": enriched}, True
    if query == _SINGLE_SAVE_QUERY and "name" in params and "group_id" in params:
        key = single_item_key(str(params.get("group_id", "")), str(params.get("name", "")))
        return _IDEMPOTENT_SINGLE_SAVE_QUERY, {**params, "ws_item_key": key}, True
    return query, params, False


class _IdempotentTx(Transaction):
    """Transaction proxy rewriting Graphiti episode writes to carry ``ws_item_key``."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def run(self, query: str, **kwargs: Any) -> Any:
        rewritten, params, _ = rewrite_episode_write(query, kwargs)
        return await self._inner.run(rewritten, **params)


class _IdempotentSession:
    """Session proxy ensuring the uniqueness constraint before write transactions."""

    def __init__(
        self, driver: IdempotentNeo4jDriver, inner: Any, *, database: str | None = None
    ) -> None:
        self._driver = driver
        self._inner = inner
        self._database = database

    async def __aenter__(self) -> _IdempotentSession:
        await self._inner.__aenter__()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self._inner.__aexit__(exc_type, exc, tb)

    async def close(self) -> None:
        await self._inner.close()

    async def run(self, query: str, **kwargs: Any) -> Any:
        rewritten, params, is_episode_write = rewrite_episode_write(query, kwargs)
        if is_episode_write:
            await self._driver.ensure_item_key_constraint(database=self._database)
        return await self._inner.run(rewritten, **params)

    async def execute_write(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        await self._driver.ensure_item_key_constraint(database=self._database)

        # Neo4j reads the time limit of a transaction from attributes of its function.
        @functools.wraps(func)
        async def _wrapped(tx: Any, *tx_args: Any, **tx_kwargs: Any) -> Any:
            return await func(_IdempotentTx(tx), *tx_args, **tx_kwargs)

        return await self._inner.execute_write(_wrapped, *args, **kwargs)


class IdempotentNeo4jDriver(Neo4jDriver):
    """Neo4jDriver with a unique constraint on ``Episodic.ws_item_key``."""

    def __init__(
        self,
        uri: str,
        user: str | None,
        password: str | None,
        database: str = "neo4j",
    ) -> None:
        self._constraints_ready: set[str] = set()
        self._constraint_lock = asyncio.Lock()
        super().__init__(uri=uri, user=user, password=password, database=database)

    async def ensure_item_key_constraint(self, database: str | None = None) -> None:
        """Create the single-item uniqueness constraint once per target database."""
        target = database or self._database
        if target in self._constraints_ready:
            return
        async with self._constraint_lock:
            if target in self._constraints_ready:
                return
            try:
                await super().execute_query(EPISODE_ITEM_KEY_CONSTRAINT, database_=target)
            except Neo4jError as exc:
                if "EquivalentSchemaRuleAlreadyExists" not in str(exc):
                    raise
            self._constraints_ready.add(target)

    async def build_indices_and_constraints(self, delete_existing: bool = False) -> None:
        await super().build_indices_and_constraints(delete_existing=delete_existing)
        if delete_existing:
            self._constraints_ready.discard(self._database)
        await self.ensure_item_key_constraint()

    def session(self, database: str | None = None) -> Any:
        return _IdempotentSession(self, super().session(database=database), database=database)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Transaction]:
        await self.ensure_item_key_constraint()
        async with super().transaction() as tx:
            yield _IdempotentTx(tx)

    async def execute_query(self, cypher_query_: LiteralString, **kwargs: Any) -> Any:
        """Run one query. A failure is logged by its type and raised unchanged.

        The text of a Neo4j error can repeat the search that caused it, and the parent class
        logs that text, so the query goes to the connection directly.
        """
        database = kwargs.get("database_")
        if isinstance(kwargs.get("params"), dict):
            rewritten, new_params, is_episode_write = rewrite_episode_write(
                cypher_query_, kwargs["params"]
            )
            call_kwargs = {**kwargs, "params": new_params}
        else:
            rewritten, call_kwargs, is_episode_write = rewrite_episode_write(cypher_query_, kwargs)
        if is_episode_write:
            await self.ensure_item_key_constraint(database=database)
        params = call_kwargs.pop("params", None) or {}
        call_kwargs.setdefault("database_", self._database)
        try:
            return await self.client.execute_query(rewritten, parameters_=params, **call_kwargs)
        except Exception as error:
            logger.error("Graph query failed (%s)", type(error).__name__)
            raise
