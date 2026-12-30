"""The Cypher that finds a graph build's episodes by tag and removes its cut attempts."""

from __future__ import annotations

TAGGED_CYPHER = """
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
LOCK_MEMBERS_CYPHER = (
    _ATTEMPT_MEMBERS
    + """
SET member.ws_cleanup_lock = true
REMOVE member.ws_cleanup_lock
RETURN collect(elementId(member)) AS locked
"""
)


DELETE_UNLINKED_CYPHER = (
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

DELETE_EPISODES_CYPHER = (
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
