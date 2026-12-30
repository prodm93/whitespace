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

# The other end is not filtered: a fact that leaves the owner's graph must be seen to be refused.
INCIDENT_FACTS_CYPHER = """
MATCH (n:Entity {uuid: $uuid, group_id: $group_id})-[r:RELATES_TO {group_id: $group_id}]-(m)
WITH DISTINCT r, m
RETURN
  r.uuid AS uuid,
  r.name AS relation,
  startNode(r).uuid AS source_id,
  endNode(r).uuid AS target_id,
  m.group_id AS other_group,
  r.fact AS fact,
  r.episodes AS episodes,
  toString(r.valid_at) AS valid_at,
  toString(r.invalid_at) AS invalid_at,
  toString(r.created_at) AS created_at
ORDER BY r.created_at DESC, r.uuid
LIMIT $limit
"""

NEIGHBOURS_CYPHER = """
MATCH (c:Entity {uuid: $center, group_id: $group_id})
      -[r:RELATES_TO {group_id: $group_id}]-(n:Entity {group_id: $group_id})
WHERE n.uuid IN $uuids
RETURN DISTINCT n.uuid AS uuid
"""

ENTITIES_CYPHER = """
MATCH (n:Entity {group_id: $group_id})
RETURN n.uuid AS uuid, coalesce(n.name, '') AS name
ORDER BY n.uuid
LIMIT $limit
"""

# The ends are not filtered: a link that leaves the owner's graph must be seen to be refused.
ACTIVE_LINKS_CYPHER = """
MATCH (a)-[r:RELATES_TO {group_id: $group_id}]->(b)
WHERE a.uuid <> b.uuid
  AND (r.valid_at IS NULL OR r.valid_at <= datetime($as_of))
  AND (r.invalid_at IS NULL OR r.invalid_at > datetime($as_of))
  AND (r.expired_at IS NULL OR r.expired_at > datetime($as_of))
RETURN
  r.uuid AS uuid,
  coalesce(r.name, '') AS relation,
  a.uuid AS source,
  b.uuid AS target,
  a.group_id AS source_group,
  b.group_id AS target_group,
  coalesce(r.fact, '') AS fact,
  coalesce(r.episodes, []) AS episodes,
  coalesce(toString(r.valid_at), '') AS valid_at,
  coalesce(toString(r.invalid_at), '') AS invalid_at,
  coalesce(toString(r.expired_at), '') AS expired_at,
  coalesce(toString(r.created_at), '') AS created_at
ORDER BY r.uuid
LIMIT $limit
"""
