"""The evidence for the selected needs, built up one search at a time and kept bounded.

Results are added in the order of the plan, so the same results give the same evidence
whatever order the searches ended in.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from whitespace.agents._evidence_build import fuller, joined
from whitespace.agents._evidence_view import render_pack
from whitespace.agents._graph_evidence import (
    EvidencePack,
    EvidenceRecord,
    EvidenceSource,
    KeyedRecord,
    PositionCoverage,
    SavedModel,
)
from whitespace.agents._ideation_briefs import SearchPlan
from whitespace.agents._ideation_pool import FactLink, bounded
from whitespace.agents._ideation_results import BriefResult, Outcome
from whitespace.retrieval_errors import CheckpointIntegrityError


class EvidenceSoFar(SavedModel):
    """The results of the first briefs of a plan, bounded to twice what is shown."""

    chain: str
    total: int
    outcomes: tuple[Outcome, ...] = ()
    links: tuple[FactLink, ...] = ()
    records: tuple[EvidenceRecord, ...] = ()
    sources: tuple[EvidenceSource, ...] = ()
    omitted: int = 0

    @property
    def next(self) -> int:
        """The index of the first brief that has no result yet."""
        return len(self.outcomes)

    @property
    def done(self) -> bool:
        return self.next == self.total


@dataclass(frozen=True, slots=True)
class CompletedRetrieval:
    plan: SearchPlan
    evidence: EvidenceSoFar


@dataclass(frozen=True, slots=True)
class PreparedIdeation:
    """What ideation starts from: the evidence, the ideas not to repeat, and both as text."""

    pack: EvidencePack
    negatives: str
    text: str


def nothing_searched(plan: SearchPlan) -> EvidenceSoFar:
    return EvidenceSoFar(chain=plan.digest, total=len(plan.briefs))


def verify(plan: SearchPlan, evidence: EvidenceSoFar) -> EvidenceSoFar:
    """Return ``evidence`` when it covers exactly the first briefs of ``plan``."""
    chain = plan.digest
    for brief in plan.briefs[: evidence.next]:
        chain = _linked(chain, brief.identity)
    if (evidence.chain, evidence.total) != (chain, len(plan.briefs)) or (
        evidence.next > evidence.total
    ):
        raise CheckpointIntegrityError("The saved search progress does not match this run.")
    return evidence


def fold(plan: SearchPlan, evidence: EvidenceSoFar, result: BriefResult) -> EvidenceSoFar:
    """Add the result of the next brief."""
    index = evidence.next
    if index >= evidence.total or plan.briefs[index].identity != result.brief:
        raise CheckpointIntegrityError("A saved search result does not match this run.")
    records = {record.record_id: record for record in result.records}
    for record in evidence.records:
        again = records.get(record.record_id)
        records[record.record_id] = joined(record, again) if again else record
    sources = {source.source_id: source for source in evidence.sources}
    for source in result.sources:
        sources[source.source_id] = fuller(sources.get(source.source_id), source)
    found = [
        FactLink(rank=rank, brief=index, record_id=record_id)
        for rank, record_id in enumerate(dict.fromkeys(r.record_id for r in result.records))
    ]
    links = sorted((*evidence.links, *found), key=lambda link: (link.rank, link.brief))
    kept, texts = bounded(plan, links, records, sources)
    kept_ids = dict.fromkeys(link.record_id for link in kept)
    return EvidenceSoFar(
        chain=_linked(evidence.chain, result.brief),
        total=evidence.total,
        outcomes=(
            *evidence.outcomes,
            Outcome(
                status=result.status,
                found=result.found,
                source_incomplete=result.source_incomplete,
            ),
        ),
        links=tuple(kept),
        records=tuple(records[i] for i in kept_ids),
        sources=tuple(texts.values()),
        omitted=evidence.omitted + result.found - len(result.records) + len(links) - len(kept),
    )


def _linked(chain: str, identity: str) -> str:
    return hashlib.sha256(f"{chain}:{identity}".encode()).hexdigest()


def assemble(completed: CompletedRetrieval, negatives: str) -> PreparedIdeation:
    """Number the kept facts and render them, with ``negatives`` once after them."""
    plan, evidence = completed.plan, verify(completed.plan, completed.evidence)
    if not evidence.done:
        raise CheckpointIntegrityError("The search did not finish for every selected gap.")
    by_id = {record.record_id: record for record in evidence.records}
    keys: dict[str, str] = {}
    found: dict[int, list[str]] = {}
    for link in evidence.links:
        key = keys.setdefault(link.record_id, f"S.{len(keys) + 1}")
        found.setdefault(link.brief, []).append(key)
    coverage = [PositionCoverage(position=p, status="unusable") for p in plan.unusable]
    for index, (brief, outcome) in enumerate(zip(plan.briefs, evidence.outcomes, strict=True)):
        coverage += [
            PositionCoverage(
                position=position,
                status=outcome.status,
                source_incomplete=outcome.source_incomplete,
                keys=tuple(found.get(index, ())),
            )
            for position in brief.positions
        ]
    pack = EvidencePack(
        coverage=tuple(sorted(coverage, key=lambda need: need.position)),
        records=tuple(KeyedRecord(key=key, record=by_id[i]) for i, key in keys.items()),
        sources=evidence.sources,
        omitted=evidence.omitted,
    )
    return PreparedIdeation(pack=pack, negatives=negatives, text=render_pack(pack) + negatives)
