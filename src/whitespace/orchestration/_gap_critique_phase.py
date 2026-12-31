"""Council judgment phase: critic, revision, and synthesis nodes for GapCouncilGraph."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection, Sequence
from typing import Any

from whitespace.agents._citations import without_invented, without_record_keys
from whitespace.agents.council._answer_prompts import with_answers
from whitespace.agents.council.gap_critic import GapCritic
from whitespace.agents.council.gap_identifier import GapIdentifier
from whitespace.agents.council.gap_synthesiser import GapSynthesiser
from whitespace.orchestration._council_common import (
    rejection,
    resolve_final,
    run_targeted_revision,
    writing_roles,
)
from whitespace.orchestration._gap_council_state import GapCouncilState
from whitespace.orchestration._gap_evidence import (
    council_evidence,
    member_context,
    record_keys,
)
from whitespace.orchestration._research_stage import ResearchStage
from whitespace.schemas.critique import CandidateLike, CriticReport
from whitespace.schemas.gap import UnmetNeed

logger = logging.getLogger(__name__)

_NEED_TEXTS = ("title", "description", "current_state", "why_unmet", "critique_notes")


async def run_critic_node(
    identifiers: dict[str, GapIdentifier],
    critic: GapCritic,
    research: ResearchStage,
    state: GapCouncilState,
) -> dict[str, Any]:
    """Score and route the candidate pool; returns an updated critic report."""
    by_role: dict[str, list[CandidateLike]] = {}
    for c in state["candidates"]:
        by_role.setdefault(c.source_role, []).append(c)
    evidence = with_answers(
        await council_evidence(set(identifiers), state, by_role, research.deduplicator, flags=True),
        state,
    )
    report = await critic.run(state["candidates"], state["profile"], evidence=evidence)
    return {"report": report}


async def run_revision_node(
    identifiers: dict[str, GapIdentifier],
    research: ResearchStage,
    state: GapCouncilState,
) -> dict[str, Any]:
    """Re-invoke flagged originators and swap revisions into the pool."""
    assert (report := state["report"]) is not None
    findings_prefix = state["findings_text"] + "\n\n"
    by_role: dict[str, list[CandidateLike]] = {}
    for c in state["candidates"]:
        by_role.setdefault(c.source_role, []).append(c)
    roles = list(identifiers)
    trails = await asyncio.gather(
        *[member_context(r, state, by_role.get(r, []), research.deduplicator) for r in roles]
    )
    contexts = {
        r: with_answers(findings_prefix + t, state) for r, t in zip(roles, trails, strict=True)
    }
    pool = await run_targeted_revision(
        {role: agent.revise for role, agent in identifiers.items()},
        report,
        state["candidates"],
        contexts,
        state["profile"],
        "GapCouncilGraph",
    )
    return {"candidates": pool, "revision_round": state["revision_round"] + 1}


async def run_synth_node(
    synthesiser: GapSynthesiser,
    research: ResearchStage,
    state: GapCouncilState,
) -> dict[str, Any]:
    """Write up the surviving candidates; return them with every rejection, storing nothing.

    The final discards are the critic's kills plus the held discards of the
    refine step. They are built only after the synthesis succeeded.
    """
    assert (report := state["report"]) is not None
    resolved = resolve_final(report)
    surviving_ids = set(resolved.ranking)
    surv: list[CandidateLike] = [c for c in state["candidates"] if c.candidate_id in surviving_ids]
    roles = writing_roles(resolved, state["candidates"])
    evidence = with_answers(
        await council_evidence(
            roles, state, {role: surv for role in roles}, research.deduplicator, flags=False
        ),
        state,
    )
    needs = await synthesiser.run(state["candidates"], resolved, evidence, state["profile"])
    known = record_keys(state)
    needs = [_as_result(need, known) for need in needs]
    kills = build_kill_items(resolved, state["candidates"], state["domain"])
    return {
        "synthesised_needs": needs,
        "final_discards": kills + state.get("held_discards", []),
    }


def _as_result(need: UnmetNeed, known: Collection[str]) -> UnmetNeed:
    """The need for readers after this run: record keys only in its provenance, and real ones."""
    texts = {
        name: without_record_keys(text) for name in _NEED_TEXTS if (text := getattr(need, name))
    }
    provenance = without_invented(need.provenance, known)
    return need.model_copy(update={**texts, "provenance": provenance})


def build_kill_items(
    report: CriticReport, pool: Sequence[CandidateLike], domain: str
) -> list[dict[str, str]]:
    """One discard item for each candidate in the pool that the critic killed."""
    by_id = {c.candidate_id: c for c in pool}
    return [
        {
            **rejection(by_id[a.candidate_id], a.objections or "killed by council critic"),
            "domain": domain,
        }
        for a in report.assessments
        if a.verdict == "kill" and a.candidate_id in by_id
    ]
