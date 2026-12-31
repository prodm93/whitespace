"""Turns what the graph tools return into evidence records and sources."""

from __future__ import annotations

from collections.abc import Iterable
from itertools import islice, zip_longest

from whitespace.agents._graph_evidence import (
    FACT_CHARS,
    NAME_CHARS,
    EvidenceRecord,
    EvidenceSource,
    clip,
)
from whitespace.domain import Edge
from whitespace.tools.graph.episodes import SourceText


def in_turns(lists: Iterable[Iterable[str]], limit: int) -> list[str]:
    """Up to ``limit`` distinct IDs, taking one from each list in turn."""
    turns = zip_longest(*(dict.fromkeys(items) for items in lists))
    return list(islice(dict.fromkeys(i for turn in turns for i in turn if i), limit))


def record_of(edge: Edge, names: dict[str, str], wanted: list[str]) -> EvidenceRecord:
    """The fact as a record that names those of its sources that are in ``wanted``."""
    values = edge.properties
    content, clipped = clip(values.get("fact", ""), FACT_CHARS)
    episodes = list(dict.fromkeys(values.get("episodes", ())))
    source_ids = tuple(i for i in episodes if i in wanted)
    return EvidenceRecord(
        record_id=edge.id,
        relation=clip(edge.edge_type, NAME_CHARS)[0],
        origin_id=edge.source_id,
        target_id=edge.target_id,
        origin_name=clip(names.get(edge.source_id, ""), NAME_CHARS)[0],
        target_name=clip(names.get(edge.target_id, ""), NAME_CHARS)[0],
        content=content,
        clipped=clipped,
        valid_from=values.get("valid_at", ""),
        valid_until=values.get("invalid_at", ""),
        recorded=values.get("created_at", ""),
        source_ids=source_ids,
        more_sources=len(episodes) - len(source_ids),
    )


def joined(first: EvidenceRecord, second: EvidenceRecord) -> EvidenceRecord:
    """One fact found twice: ``first``, with the sources and names that only ``second`` has."""
    source_ids = tuple(dict.fromkeys((*first.source_ids, *second.source_ids)))
    total = max(len(r.source_ids) + r.more_sources for r in (first, second))
    return first.model_copy(
        update={
            "origin_name": first.origin_name or second.origin_name,
            "target_name": first.target_name or second.target_name,
            "source_ids": source_ids,
            "more_sources": max(0, total - len(source_ids)),
        }
    )


def fuller(first: EvidenceSource | None, second: EvidenceSource) -> EvidenceSource:
    """One source read twice: ``first``, unless only ``second`` has the text or the name."""
    if first is None or (not first.excerpt and (second.excerpt or not first.name)):
        return second
    return first


def source_of(source_id: str, texts: dict[str, SourceText] | None) -> EvidenceSource:
    """The source with its text; ``texts`` is ``None`` when the read of the texts failed."""
    if texts is None:
        return EvidenceSource(source_id=source_id, status="unread")
    if source_id not in texts:
        return EvidenceSource(source_id=source_id, status="missing")
    text = texts[source_id]
    return EvidenceSource(
        source_id=source_id,
        name=clip(text.name, NAME_CHARS)[0],
        date=text.date,
        excerpt=text.excerpt,
        clipped=text.clipped,
        status="read",
    )
