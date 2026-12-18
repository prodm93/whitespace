"""Cross-run memory assembly: what earlier runs teach the current one.

Loads prior output, rejections, executed queries and stored findings from
the session store and shapes them for the councils. Query and finding memory
is exact-domain only: paid-for searches are not repeated within the same
domain. Cross-run memory from other domains travels in a labelled neighbour
channel so councils can judge relevance inline. A fresh start skips all of
this.
"""

from __future__ import annotations

import logging

from whitespace.orchestration._gap_history import assemble_gap_memory, read_history
from whitespace.orchestration._research_stage import RunMemory
from whitespace.store.base import SessionStore
from whitespace.tools.dedup import SemanticDeduplicator

logger = logging.getLogger(__name__)

_MAX_MEMORY_ITEMS = 40


async def load_gap_memory(
    store: SessionStore | None,
    domain: str,
    scorer: SemanticDeduplicator,
) -> RunMemory:
    """Assemble everything the gap run should remember from earlier runs.

    The history is read once and shaped by ``assemble_gap_memory``.
    """
    if store is None:
        return RunMemory()
    return await assemble_gap_memory(await read_history(store), domain, scorer)


async def load_ideation_negatives(store: SessionStore | None) -> str:
    """Prior proposals and rejected ideas as a do-not-repeat block."""
    if store is None:
        return ""
    proposals = await store.get_all_previous_proposals()
    discards = await store.list_discards("idea")
    if not proposals and not discards:
        return ""
    lines = [
        f"- [already proposed] {p.title}: {p.problem_statement}"
        for p in proposals[:_MAX_MEMORY_ITEMS]
    ]
    lines += [
        f"- [previously rejected: {d['reason']}] {d['title']}: {d['description']}"
        for d in discards[:_MAX_MEMORY_ITEMS]
    ]
    return (
        "\n\n## ALREADY GENERATED OR REJECTED IDEAS\n\n"
        "Do NOT repeat or trivially vary any of these. Rejected entries "
        "include the reason; treat them as settled.\n\n" + "\n".join(lines)
    )


async def load_ideation_prior_texts(store: SessionStore | None) -> list[str]:
    """Prior proposals and rejected ideas as texts for the duplicate gate."""
    if store is None:
        return []
    proposals = await store.get_all_previous_proposals()
    discards = await store.list_discards("idea")
    return [f"{p.title}: {p.problem_statement}" for p in proposals] + [
        f"{d['title']}: {d['description']}" for d in discards
    ]
