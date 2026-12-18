"""In-memory Neo4j client double enforcing single-property UNIQUE constraints on :Episodic."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from neo4j.exceptions import ConstraintError


class ConstraintNeo4jClient:
    """Simulated Neo4j async client enforcing ``ws_item_key IS UNIQUE`` with rollback."""

    def __init__(self) -> None:
        self.constraints: set[str] = set()
        self.ddl_queries: list[str] = []
        self.nodes: dict[str, dict[str, Any]] = {}
        self.unique_index: dict[str, str] = {}

    async def execute_query(self, query: str, **_kw: Any) -> tuple[list[Any], None, None]:
        if "CREATE CONSTRAINT" in query:
            self.ddl_queries.append(query)
            if "ws_item_key IS UNIQUE" in query:
                self.constraints.add("ws_item_key")
        return [], None, None

    def session(self, **_kw: Any) -> _ConstraintSession:
        return _ConstraintSession(self)

    async def close(self) -> None:
        return None


class _ConstraintSession:
    def __init__(self, db: ConstraintNeo4jClient) -> None:
        self._db = db

    async def __aenter__(self) -> _ConstraintSession:
        return self

    async def __aexit__(self, *_a: Any) -> None:
        return None

    async def close(self) -> None:
        return None

    async def execute_write(self, func: Any, *args: Any, **kwargs: Any) -> Any:
        staged_nodes = dict(self._db.nodes)
        staged_unique = dict(self._db.unique_index)
        tx = _ConstraintTx(self._db, staged_nodes, staged_unique)
        result = await func(tx, *args, **kwargs)
        self._db.nodes = staged_nodes
        self._db.unique_index = staged_unique
        return result


class _ConstraintTx:
    def __init__(
        self,
        db: ConstraintNeo4jClient,
        staged_nodes: dict[str, dict[str, Any]],
        staged_unique: dict[str, str],
    ) -> None:
        self._db = db
        self._nodes = staged_nodes
        self._unique = staged_unique

    async def run(self, query: str, **params: Any) -> Any:
        if "MERGE (n:Episodic" in query and "episodes" in params:
            assert "ws_item_key: episode.ws_item_key" in query
            for ep in params["episodes"]:
                key = ep.get("ws_item_key")
                ep_uuid = ep["uuid"]
                if key is not None and "ws_item_key" in self._db.constraints:
                    existing_uuid = self._unique.get(key)
                    if existing_uuid is not None and existing_uuid != ep_uuid:
                        raise ConstraintError(
                            "Neo.ClientError.Schema.ConstraintValidationFailed",
                            f"Duplicate ws_item_key {key}",
                        )
                    self._unique[key] = ep_uuid
                self._nodes[ep_uuid] = dict(ep)
        return MagicMock()


class DbEpisodes:
    """Episode query adapter over ``ConstraintNeo4jClient``."""

    def __init__(self, db: ConstraintNeo4jClient) -> None:
        self._db = db

    async def tagged(self, group_id: str, tags: list[str]) -> list[dict[str, Any]]:
        out = []
        for ep_uuid, ep in self._db.nodes.items():
            if ep["group_id"] != group_id:
                continue
            if any(ep["name"].endswith(f" #ws:{t}") or f" #ws:{t}:" in ep["name"] for t in tags):
                out.append({"uuid": ep_uuid, "name": ep["name"], "linked": True})
        return out

    async def delete_unlinked(self, _group_id: str, _uuids: list[str], _run_tags: list[str]) -> int:
        return 0

    async def delete_episodes(self, _group_id: str, uuids: list[str], _run_tags: list[str]) -> int:
        for ep_uuid in uuids:
            self._db.nodes.pop(ep_uuid, None)
        return len(uuids)
