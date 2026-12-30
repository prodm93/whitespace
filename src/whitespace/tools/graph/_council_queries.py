"""Read queries of the councils. Each one names the owner on every record that it touches."""

from __future__ import annotations

MATCH_ENTITY_CYPHER = """
MATCH (n:Entity)
WHERE n.group_id = $group_id
  AND toLower(n.name) CONTAINS toLower($entity_name)
RETURN n.uuid AS uuid, n.name AS name
ORDER BY size(n.name), n.name, n.uuid
LIMIT 2
"""
