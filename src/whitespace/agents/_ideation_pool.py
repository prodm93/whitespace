"""The facts kept while the needs are searched: the best of each need first, within a bound."""

from __future__ import annotations

from whitespace.agents._evidence_text import fact_line
from whitespace.agents._evidence_view import ENVELOPE_CHARS, first_share
from whitespace.agents._graph_evidence import EvidenceRecord, EvidenceSource, SavedModel
from whitespace.agents._ideation_briefs import SearchPlan
from whitespace.agents._ideation_results import without_excerpt

_POOL_CHARS = 2 * ENVELOPE_CHARS
_KEY_ROOM = "S.99999"
# The key, the arrow, the quotes and the dates around the texts of a fact.
_LINE_ROOM = 120


class FactLink(SavedModel):
    """A fact found by a brief at a rank; both count from zero."""

    rank: int
    brief: int
    record_id: str


def bounded(
    plan: SearchPlan,
    links: list[FactLink],
    records: dict[str, EvidenceRecord],
    sources: dict[str, EvidenceSource],
) -> tuple[list[FactLink], dict[str, EvidenceSource]]:
    """The best links and the sources they need, within the pool.

    The best fact of a need that fits the need's own share is always kept; its source text
    is kept while there is room. The others are kept in order until one does not fit.
    """
    own = {
        link
        for link in links
        if link.rank == 0
        and _fits(
            records[link.record_id],
            first_share(plan.total, plan.briefs[link.brief].positions[0]),
        )
    }
    room = _POOL_CHARS - sum(_size(records[i]) for i in {link.record_id for link in own})
    kept: list[FactLink] = []
    texts: dict[str, EvidenceSource] = {}
    seen = {link.record_id for link in own}
    full = False
    for link in links:
        record = records[link.record_id]
        fresh = [sources[i] for i in record.source_ids if i in sources and i not in texts]
        cost = sum(len(s.excerpt) + len(s.name) for s in fresh)
        cost += len(_KEY_ROOM) if link.record_id in seen else _size(record)
        if link in own:
            if cost > room:
                fresh = [without_excerpt(source) for source in fresh]
                cost = sum(len(source.name) for source in fresh)
            if cost > room:
                fresh, cost = [], 0
        elif full or cost > room:
            full = True
            continue
        kept.append(link)
        seen.add(link.record_id)
        texts |= {source.source_id: source for source in fresh}
        room -= cost
    return kept, texts


def _fits(record: EvidenceRecord, share: int) -> bool:
    return _size(record) - _LINE_ROOM <= share and len(fact_line(_KEY_ROOM, record)) <= share


def _size(record: EvidenceRecord) -> int:
    """About the characters of the fact when it is shown, without rendering it."""
    texts = (record.content, record.origin_name, record.target_name, record.relation)
    return sum(map(len, texts)) + _LINE_ROOM
