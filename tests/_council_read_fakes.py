"""Graph read doubles for the council paths: a real Graphiti over canned rows, and a session."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from _real_graphiti_helpers import RecordingNeo4j, graphiti_over

from whitespace.tools.graph_tools import GraphTools


def edge_row(number: int, *, group_id: str = "u1", **values: Any) -> dict[str, Any]:
    """One fact row as the graph database returns it to Graphiti."""
    return {
        "uuid": f"edge-{number}",
        "source_node_uuid": f"node-{number}",
        "target_node_uuid": f"node-{number + 1}",
        "group_id": group_id,
        "name": "LIMITS",
        "fact": f"fact {number}",
        "episodes": [f"episode-{number}"],
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "expired_at": None,
        "valid_at": None,
        "invalid_at": None,
        "attributes": {},
        **values,
    }


class RowsNeo4j(RecordingNeo4j):
    """Answers every read with the first ``limit`` rows, after a turn of the event loop."""

    def __init__(self, rows: list[dict[str, Any]], error: Exception | None = None) -> None:
        super().__init__(lambda _query, _params: None)
        self.rows = rows
        self.error = error

    async def execute_query(
        self, cypher: str, /, parameters_: dict[str, Any] | None = None, **params: Any
    ) -> Any:
        if cypher.lstrip().upper().startswith("CREATE "):
            return [], None, None
        await asyncio.sleep(0)
        if self.error is not None:
            raise self.error
        limit = {**(parameters_ or {}), **params}.get("limit", 0)
        return self.rows[:limit], None, None


async def _slow_vector(input_data: Any) -> list[float]:
    """Yields to the event loop, so searches that start together overlap."""
    await asyncio.sleep(0)
    return [0.1, 0.2]


class FakeSession:
    """A Neo4j session that answers each query through ``answer(query, params)``."""

    def __init__(self, answer: Callable[[str, dict[str, Any]], list[dict[str, Any]]]) -> None:
        self._answer = answer

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def run(self, query: Any, **params: Any) -> Any:
        rows = self._answer(getattr(query, "text", query), params)

        async def records() -> Any:
            for row in rows:
                yield SimpleNamespace(data=lambda row=row: row)

        return records()


def graph_tools(
    monkeypatch: pytest.MonkeyPatch,
    rows: list[dict[str, Any]] | None = None,
    *,
    error: Exception | None = None,
    answer: Callable[[str, dict[str, Any]], list[dict[str, Any]]] = lambda _q, _p: [],
) -> GraphTools:
    """The product's graph tools over a real Graphiti that reads ``rows``."""
    graphiti = graphiti_over(RowsNeo4j(rows or [], error))
    monkeypatch.setattr(graphiti.clients.embedder, "create", _slow_vector)
    session = SimpleNamespace(session=lambda **_kw: FakeSession(answer))
    return GraphTools(
        SimpleNamespace(graphiti=graphiti),  # type: ignore[arg-type]
        SimpleNamespace(driver=session, database="neo4j"),  # type: ignore[arg-type]
    )
