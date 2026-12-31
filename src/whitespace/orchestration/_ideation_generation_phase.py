"""Ideation first half: ideator fan-out, novelty check and question gate nodes."""

from __future__ import annotations

import logging
from collections import Counter
from typing import Any

from whitespace.agents._council_explorer import CouncilExploration
from whitespace.agents._ideation_evidence import PreparedIdeation
from whitespace.agents.council._question_proposals import resolve_question_candidate_ids
from whitespace.agents.council.idea_ideator import IdeaIdeator
from whitespace.agents.council.prior_art_agent import PriorArtAgent
from whitespace.agents.council.question_gate import QuestionGate
from whitespace.orchestration._council_common import (
    assign_candidate_ids,
    collect_batches,
    rejection,
)
from whitespace.orchestration._council_sessions import member_sessions
from whitespace.orchestration._ideation_council_state import IdeationCouncilState
from whitespace.orchestration._ideation_views import with_shown_keys
from whitespace.schemas.idea import CandidateIdea

logger = logging.getLogger(__name__)

NOVELTY_DROP_REASON = "identified (semi-)duplicate during novelty check"


def prepared_evidence(state: IdeationCouncilState) -> PreparedIdeation | None:
    """The evidence that the run started from, when it was saved with the state."""
    pack = state.get("initial_evidence")
    if pack is None:
        return None
    return PreparedIdeation(pack, state.get("negative_context", ""), state["graph_context"])


async def run_ideators_node(
    ideators: dict[str, IdeaIdeator],
    state: IdeationCouncilState,
    exploration: CouncilExploration | None = None,
) -> dict[str, Any]:
    """Each ideator explores the graph for the selected needs, then proposes ideas and questions."""
    roles = list(ideators)
    prepared = prepared_evidence(state)
    known = {i.record.record_id: i.key for i in prepared.pack.records} if prepared else {}
    async with member_sessions(exploration, roles, "I", known) as sessions:
        tasks = [
            ideators[role].run(
                state["selected_needs"],
                state["graph_context"],
                state["profile"],
                session=sessions.get(role),
                prepared=prepared,
            )
            for role in roles
        ]
        batches = await collect_batches(roles, tasks, "IdeationCouncilGraph", require_any=True)
    pool = assign_candidate_ids([(role, output.ideas) for role, output in batches])
    logger.info(
        "IdeationCouncilGraph: %d/%d ideators succeeded (%d candidates)",
        len(batches),
        len(roles),
        len(pool),
    )
    return {
        "candidates": pool,
        "evidence_by_role": {role: out.records for role, out in batches if out.records},
        "proposed_questions": resolve_question_candidate_ids(
            [question for _, output in batches for question in output.proposed_questions],
            pool,
        ),
        "report": None,
        "revision_round": 0,
    }


def novelty_discard(idea: CandidateIdea) -> dict[str, str]:
    return rejection(idea, NOVELTY_DROP_REASON)


async def run_novelty_node(
    ideators: dict[str, IdeaIdeator], prior_art: PriorArtAgent, state: IdeationCouncilState
) -> dict[str, Any]:
    """Each ideator novelty-checks its own ideas and prunes duplicates."""
    by_role: dict[str, list[CandidateIdea]] = {}
    for candidate in state["candidates"]:
        by_role.setdefault(candidate.source_role, []).append(candidate)
    roles = [role for role in by_role if role in ideators]
    tasks = [ideators[role].novelty_filter(by_role[role], prior_art) for role in roles]
    batches = await collect_batches(roles, tasks, "IdeationCouncilGraph.novelty", require_any=True)
    survivors = with_shown_keys([c for _, (kept, _) in batches for c in kept], state)
    discards = [novelty_discard(c) for _, (_, dropped) in batches for c in dropped]
    logger.info(
        "IdeationCouncilGraph: novelty filter kept %d/%d candidates",
        len(survivors),
        len(state["candidates"]),
    )
    return {"candidates": survivors, "discards": discards}


def build_ideation_summary(pool: list[CandidateIdea], removed: int) -> str:
    """The run summary the question gate reads at the end of the ideation first half."""
    counts = Counter(c.source_role for c in pool)
    per_role = ", ".join(f"{role}: {n}" for role, n in counts.items())
    lines = [
        f"Candidates: {len(pool)} ({per_role})",
        f"Removed as duplicates of existing work before this point: {removed}",
    ]
    lines += [f"- [{c.candidate_id}] {c.title}" for c in pool]
    return "\n".join(lines)


async def run_ideation_question_gate_node(
    gate: QuestionGate | None, state: IdeationCouncilState
) -> dict[str, Any]:
    """Let the question gate decide whether this ideation run pauses to ask the user."""
    proposals = state.get("proposed_questions", [])
    if state.get("questions_enabled") is not True or gate is None or not proposals:
        return {"pending_questions": []}
    pool = state.get("candidates", [])
    ids = {c.candidate_id for c in pool}
    proposals = [p for p in proposals if p.purpose != "unlock" or p.related_candidate_id in ids]
    summary = build_ideation_summary(pool, len(state.get("discards", [])))
    decision = await gate.judge(proposals, summary, "ideation", state["run_id"], state["domain"])
    return {"pending_questions": decision.questions}
