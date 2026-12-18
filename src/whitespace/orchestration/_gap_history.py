"""The gap history of earlier runs: read once, assembled into a run memory, and the exact texts
that the memory and the duplicate gate will embed."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from whitespace.orchestration._memory_scoring import _render_neighbours, _score_neighbours
from whitespace.orchestration._research_stage import RunMemory
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.research import RawFinding
from whitespace.store.base import SessionStore
from whitespace.tools.dedup import EMBED_CHARS, SemanticDeduplicator

logger = logging.getLogger(__name__)

_MAX_MEMORY_ITEMS = 40


def _normalise(domain: str | None) -> str:
    return domain.strip().lower() if domain else ""


async def read_history(store: SessionStore) -> dict[str, Any]:
    """The tenant's gap runs, gap rejections and stored findings, as JSON-ready lists."""
    gap_runs = await store.list_gap_runs()
    discards = await store.list_discards("gap")
    findings = await store.list_raw_findings()
    return {
        "gap_runs": [
            {"domain": run.domain, "needs": [n.model_dump(mode="json") for n in run.needs]}
            for run in gap_runs
        ],
        "discards": [dict(d) for d in discards],
        "findings": [f.model_dump(mode="json") for f in findings],
    }


@dataclass
class _Split:
    exact_needs: list[UnmetNeed]
    exact_discards: list[dict[str, str]]
    exact_findings: list[RawFinding]
    other_needs: list[tuple[str | None, UnmetNeed]]
    other_discards: list[dict[str, str]]
    other_findings: list[RawFinding]


def _split(history: dict[str, Any], domain: str) -> _Split:
    norm = _normalise(domain)
    runs = [
        (run["domain"], [UnmetNeed.model_validate(n) for n in run["needs"]])
        for run in history["gap_runs"]
    ]
    discards: list[dict[str, str]] = history["discards"]
    findings = [RawFinding.model_validate(f) for f in history["findings"]]
    return _Split(
        exact_needs=[n for d, needs in runs if _normalise(d) == norm for n in needs],
        exact_discards=[d for d in discards if _normalise(d.get("domain")) == norm],
        exact_findings=[f for f in findings if _normalise(f.domain) == norm],
        other_needs=[(d, n) for d, needs in runs if _normalise(d) != norm for n in needs],
        other_discards=[d for d in discards if _normalise(d.get("domain")) != norm],
        other_findings=[f for f in findings if _normalise(f.domain) != norm],
    )


def _prior_texts(split: _Split) -> list[str]:
    return [f"{n.title}: {n.description}" for n in split.exact_needs] + [
        f"{d['title']}: {d['description']}" for d in split.exact_discards
    ]


async def assemble_gap_memory(
    history: dict[str, Any],
    domain: str,
    scorer: SemanticDeduplicator,
    *,
    score_neighbours: bool = True,
) -> RunMemory:
    """Shape the history for the gap run.

    Items of the same domain feed the exact bucket; items of other domains are scored
    against the domain string and, above the neighbour floor, rendered into a labelled
    block for the identifiers to judge inline. With ``score_neighbours=False``, the
    other-domain semantic scoring is bypassed completely.
    """
    split = _split(history, domain)
    if split.exact_needs or split.exact_discards or split.exact_findings:
        logger.info(
            "load_gap_memory: exact: %d needs, %d discards, %d findings",
            len(split.exact_needs),
            len(split.exact_discards),
            len(split.exact_findings),
        )
    queries: list[str] = []
    for finding in split.exact_findings:
        if finding.query not in queries:
            queries.append(finding.query)
    memory_lines = [
        f"- [previously surfaced] {n.title}: {n.description}"
        for n in split.exact_needs[:_MAX_MEMORY_ITEMS]
    ]
    memory_lines += [
        f"- [previously rejected: {d['reason']}] {d['title']}: {d['description']}"
        for d in split.exact_discards[:_MAX_MEMORY_ITEMS]
    ]
    neighbour_items = (
        await _score_neighbours(
            domain, split.other_needs, split.other_discards, split.other_findings, scorer
        )
        if score_neighbours
        else []
    )
    return RunMemory(
        prior_queries=queries,
        prior_findings=split.exact_findings,
        memory="\n".join(memory_lines),
        prior_texts=_prior_texts(split),
        neighbours=_render_neighbours(neighbour_items),
    )


def history_texts(history: dict[str, Any], domain: str) -> list[str]:
    """Every text that ``assemble_gap_memory`` and the duplicate gate embed, cut as embedded.

    The items of other domains and the domain text (scored as neighbours), and the earlier
    needs and rejections of the same domain (the gate's reference). The stored findings of
    the same domain are not here; they are embedded with the new findings.
    """
    split = _split(history, domain)
    neighbours = (
        [f"{n.title}: {n.description}" for _, n in split.other_needs]
        + [f"{d['title']}: {d['description']}" for d in split.other_discards]
        + [f"{f.title}: {f.content}" for f in split.other_findings]
    )
    texts = neighbours + ([domain] if neighbours else []) + _prior_texts(split)
    return list(dict.fromkeys(text[:EMBED_CHARS] for text in texts))
