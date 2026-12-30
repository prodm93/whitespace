"""Fact rows returned by Neo4j."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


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
