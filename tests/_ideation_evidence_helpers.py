"""Search results and prepared evidence for the ideation tests."""

from __future__ import annotations

from typing import Any

from whitespace.agents._graph_evidence import EvidencePack, EvidenceRecord, EvidenceSource
from whitespace.agents._ideation_briefs import SearchPlan, build_briefs
from whitespace.agents._ideation_evidence import (
    CompletedRetrieval,
    PreparedIdeation,
    assemble,
    fold,
    nothing_searched,
)
from whitespace.agents._ideation_results import BriefResult
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.profile import ProfessionalProfile


def need(title: str, **values: Any) -> UnmetNeed:
    texts = {"description": "", "current_state": "", "why_unmet": "", **values}
    return UnmetNeed(title=title, **texts)


def plan_for(*titles: str) -> SearchPlan:
    return build_briefs([need(title) for title in titles], ProfessionalProfile())


def fact(name: str, *sources: str, content: str = "", **values: Any) -> EvidenceRecord:
    return EvidenceRecord(
        record_id=name,
        relation="LIMITS",
        origin_id=f"{name}-from",
        target_id=f"{name}-to",
        origin_name="Patch",
        target_name="Signal",
        content=content or f"fact {name}",
        source_ids=sources,
        **values,
    )


def source(name: str, excerpt: str = "source text", **values: Any) -> EvidenceSource:
    status = values.pop("status", "read")
    return EvidenceSource(source_id=name, name=name, excerpt=excerpt, status=status, **values)


def hits(*records: EvidenceRecord, sources: tuple[EvidenceSource, ...] = ()) -> dict[str, Any]:
    return {"status": "hits", "found": len(records), "records": records, "sources": sources}


def completed(plan: SearchPlan, *results: dict[str, Any]) -> CompletedRetrieval:
    evidence = nothing_searched(plan)
    for brief, values in zip(plan.briefs, results, strict=True):
        evidence = fold(plan, evidence, BriefResult(brief=brief.identity, **values))
    return CompletedRetrieval(plan, evidence)


def prepared(plan: SearchPlan, *results: dict[str, Any], negatives: str = "") -> PreparedIdeation:
    return assemble(completed(plan, *results), negatives)


async def graph_context(
    needs: list[UnmetNeed],
    profile: ProfessionalProfile,
    fresh_start: bool,
    *,
    completed: CompletedRetrieval | None = None,
) -> PreparedIdeation:
    """Stands in for the pipeline's context where a test is not about retrieval."""
    return PreparedIdeation(pack=EvidencePack(coverage=()), negatives="", text="Graph context")
