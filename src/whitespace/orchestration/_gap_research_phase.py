"""Council research phase: query, search, build and identifier nodes for GapCouncilGraph."""

from __future__ import annotations

import inspect
import logging
from typing import Any

from whitespace.agents._council_explorer import CouncilExploration
from whitespace.agents._graph_items import GraphBuildError, nothing_added
from whitespace.agents.council._question_proposals import resolve_question_candidate_ids
from whitespace.agents.council.gap_identifier import GapIdentifier
from whitespace.orchestration._council_common import assign_candidate_ids, collect_batches
from whitespace.orchestration._council_sessions import member_sessions
from whitespace.orchestration._gap_council_state import GapCouncilState
from whitespace.orchestration._research_stage import ResearchStage, format_findings

logger = logging.getLogger(__name__)


async def run_craft_queries_node(
    identifiers: dict[str, GapIdentifier], state: GapCouncilState
) -> dict[str, Any]:
    """Each identifier writes queries; duplicates across identifiers are dropped."""
    roles = list(identifiers)
    memory = state["run_memory"]
    tasks = [
        identifiers[role].craft_queries(
            state["domain"], state["profile"], memory.prior_queries, memory.neighbours
        )
        for role in roles
    ]
    batches = await collect_batches(roles, tasks, "GapCouncilGraph.queries", require_any=True)
    queries: list[str] = []
    for _, batch in batches:
        queries.extend(q for q in batch if q not in queries)
    return {"queries": queries}


async def run_search_node(research: ResearchStage, state: GapCouncilState) -> dict[str, Any]:
    """Run every query, drop near-duplicates and render the findings channel."""
    findings = await research.research(
        state["queries"],
        domain=state["domain"],
        keep_findings=state["keep_findings"],
        run_id=state["run_id"],
        prior_queries=state["run_memory"].prior_queries,
        prior_findings=state["run_memory"].prior_findings,
    )
    return {"findings": findings, "findings_text": format_findings(findings)}


async def run_build_node(research: ResearchStage, state: GapCouncilState) -> dict[str, Any]:
    """Infer the ontology when the state has none, then build the graph once from every item."""
    findings = state["findings"]
    ontology = state.get("ontology")
    if ontology is None:
        ontology = await research.infer_ontology(state["doc_paths"], findings)
    result = await research.ingest(state["doc_paths"], findings, ontology, run_id=state["run_id"])
    total_items = len(state["doc_paths"]) + len(findings)
    if total_items > 0 and result.documents_processed == 0 and result.documents_failed > 0:
        raise GraphBuildError(nothing_added(total_items))
    clean = getattr(research, "clean_run_duplicates", None)
    if total_items > 0 and inspect.iscoroutinefunction(clean):
        await clean(state["run_id"], total_items)
    return {"ontology": ontology}


async def run_identifiers_node(
    identifiers: dict[str, GapIdentifier],
    research: ResearchStage,
    state: GapCouncilState,
    exploration: CouncilExploration | None = None,
    *,
    gate_prior: bool = True,
    defer_discards: bool = False,
) -> dict[str, Any]:
    """Each identifier analyses both channels; the pool passes the duplicate gate.

    With an ``exploration`` each identifier has private graph tools on one shared time limit.
    """
    roles = list(identifiers)
    mem = state["run_memory"]
    async with member_sessions(exploration, roles, "G") as sessions:
        tasks = [
            identifiers[role].run(
                state["profile"],
                state["findings_text"],
                mem.memory,
                mem.neighbours,
                domain=state["domain"],
                session=sessions.get(role),
            )
            for role in roles
        ]
        batches = await collect_batches(roles, tasks, "GapCouncilGraph", require_any=True)
    pool = assign_candidate_ids([(role, out.gaps) for role, out in batches])
    held = list(state.get("held_discards", []))
    if gate_prior and defer_discards:
        pool, flags, kills = await research.evaluate_gate(
            pool, state["run_memory"].prior_texts, state["domain"]
        )
        held = held + kills
    elif gate_prior:
        pool, flags = await research.gate_pool(
            pool, state["run_memory"].prior_texts, state["run_id"], "gap", state["domain"]
        )
    else:
        flags = {}
    proposals = resolve_question_candidate_ids(
        [question for _, output in batches for question in output.proposed_questions],
        pool,
    )
    logger.info("GapCouncilGraph: %d candidates after gate", len(pool))
    result: dict[str, Any] = {
        "candidates": pool,
        "proposed_questions": proposals,
        "gate_flags": flags,
        "findings_by_role": {role: out.findings for role, out in batches},
        "evidence_by_role": {role: out.records for role, out in batches if out.records},
        "report": None,
        "revision_round": 0,
    }
    if defer_discards:
        result["held_discards"] = held
    return result
