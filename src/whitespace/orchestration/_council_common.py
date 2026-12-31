"""Shared council-graph mechanics: ID assignment, delegation routing, resolution."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TypeVar

from whitespace.agents._citations import without_keys
from whitespace.retrieval_errors import RetrievalFatalError
from whitespace.schemas.critique import CandidateLike, CriticReport
from whitespace.schemas.profile import ProfessionalProfile

logger = logging.getLogger(__name__)

MAX_REVISION_ROUNDS = 2
SCORE_BAR = 5

C = TypeVar("C", bound=CandidateLike)
T = TypeVar("T")


class AllCouncilMembersFailedError(RuntimeError):
    """Every parallel member of a council phase failed with an exception."""


async def collect_batches(
    roles: list[str],
    tasks: Sequence[Awaitable[T]],
    label: str,
    *,
    require_any: bool = False,
) -> list[tuple[str, T]]:
    """Gather per-role tasks, dropping individual failures with a warning.

    Cancellation and fatal retrieval errors are always propagated. When
    ``require_any`` is true and every scheduled role failed, raises
    ``AllCouncilMembersFailedError``, so that complete failure is never mistaken
    for a legitimately empty result.
    """
    raw = await asyncio.gather(*tasks, return_exceptions=True)
    for outcome in raw:
        if isinstance(outcome, RetrievalFatalError):
            raise outcome
    batches: list[tuple[str, T]] = []
    errors: list[BaseException] = []
    for role, outcome in zip(roles, raw, strict=True):
        if isinstance(outcome, BaseException):
            if not isinstance(outcome, Exception):
                raise outcome
            logger.warning("%s: %s failed: %s", label, role, outcome)
            errors.append(outcome)
            continue
        batches.append((role, outcome))
    if require_any and roles and not batches:
        raise AllCouncilMembersFailedError(f"{label}: all {len(roles)} members failed") from errors[
            0
        ]
    return batches


def should_revise(report: CriticReport | None, revision_round: int) -> bool:
    """Whether the critic's verdicts demand a targeted revision round."""
    return bool(
        report is not None and report.delegations() and revision_round < MAX_REVISION_ROUNDS
    )


Reviser = Callable[
    [list[tuple[C, str]], str, ProfessionalProfile],
    Awaitable[list[C]],
]


async def run_targeted_revision(
    revisers: Mapping[str, Reviser[C]],
    report: CriticReport,
    pool: list[C],
    contexts: Mapping[str, str],
    profile: ProfessionalProfile,
    label: str,
) -> list[C]:
    """Re-invoke only the flagged originators, then swap revisions into the pool.

    ``contexts`` maps each role to the evidence it revises against; its
    own exploration findings for gap identifiers, the shared ideation
    context for ideators.
    """
    grouped = group_delegations(report, pool)
    roles = [role for role in grouped if role in revisers]
    tasks = [revisers[role](grouped[role], contexts.get(role, ""), profile) for role in roles]
    batches = await collect_batches(roles, tasks, label)
    revised = [candidate for _, batch in batches for candidate in batch]
    return replace_candidates(pool, revised)


def assign_candidate_ids(batches: list[tuple[str, list[C]]]) -> list[C]:
    """Flatten fan-out results into one pool with stable IDs and source roles."""
    pool: list[C] = []
    for role, candidates in batches:
        for i, candidate in enumerate(candidates, 1):
            candidate.candidate_id = f"{role}-{i}"
            candidate.source_role = role
            pool.append(candidate)
    return pool


def group_delegations(
    report: CriticReport,
    pool: list[C],
) -> dict[str, list[tuple[C, str]]]:
    """Group delegate_back candidates by originating role, with critic feedback."""
    by_id = {c.candidate_id: c for c in pool}
    grouped: dict[str, list[tuple[C, str]]] = {}
    for assessment in report.delegations():
        candidate = by_id.get(assessment.candidate_id)
        if candidate is None:
            continue
        feedback = assessment.feedback_for_originator or assessment.objections or ""
        grouped.setdefault(candidate.source_role, []).append((candidate, feedback))
    return grouped


def replace_candidates(pool: list[C], revised: list[C]) -> list[C]:
    """Swap revised candidates into the pool by ID, preserving pool order."""
    by_id = {c.candidate_id: c for c in revised}
    return [by_id.get(c.candidate_id, c) for c in pool]


def rejection(candidate: CandidateLike, reason: str) -> dict[str, str]:
    """The candidate as a rejection for later runs, which have other records under the same keys."""
    texts = {"title": candidate.title, "description": candidate.description, "reason": reason}
    return {name: without_keys(text) for name, text in texts.items()}


def build_flag_evidence(flags: dict[str, str]) -> str:
    """Render a RESEMBLES PRIOR WORK section from gate flags for the critic."""
    if not flags:
        return ""
    lines = [f"- {cid}: {note}" for cid, note in flags.items()]
    return (
        "\n\n## RESEMBLES PRIOR WORK\n\n"
        "The following candidates scored close to output from previous runs. For each, judge "
        "explicitly whether it adds genuinely new insight beyond the prior text before deciding "
        "keep or kill.\n\n" + "\n".join(lines)
    )


def writing_roles(report: CriticReport, pool: Sequence[CandidateLike]) -> set[str]:
    """The roles behind the surviving candidates and behind those they were merged with."""
    origin = {candidate.candidate_id: candidate.source_role for candidate in pool}
    surviving = set(report.ranking)
    merged = {
        other
        for assessment in report.assessments
        if assessment.candidate_id in surviving
        for other in assessment.merge_with
    }
    return {origin[candidate_id] for candidate_id in surviving | merged if candidate_id in origin}


def resolve_final(report: CriticReport) -> CriticReport:
    """Resolve unresolved delegate_back verdicts once revision rounds are spent.

    A pending candidate is kept if every score clears the bar, else killed;
    per the migration spec's guard-trip rule.
    """
    assessments = []
    promoted: list[str] = []
    for assessment in report.assessments:
        if assessment.verdict == "delegate_back":
            if assessment.scores and min(assessment.scores.values()) >= SCORE_BAR:
                assessment = assessment.model_copy(update={"verdict": "keep"})
                promoted.append(assessment.candidate_id)
                logger.info("resolve_final: %s promoted to keep", assessment.candidate_id)
            else:
                assessment = assessment.model_copy(update={"verdict": "kill"})
                logger.info("resolve_final: %s demoted to kill", assessment.candidate_id)
        assessments.append(assessment)
    absorbed = {
        merge_id
        for a in assessments
        if a.verdict in ("keep", "develop_self")
        for merge_id in a.merge_with
    }
    ranking = [cid for cid in report.ranking if cid not in absorbed]
    ranking += [cid for cid in promoted if cid not in ranking and cid not in absorbed]
    return CriticReport(assessments=assessments, ranking=ranking)
