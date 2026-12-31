"""Storing the result of a council run in the session store."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from whitespace.retrieval_errors import CheckpointIntegrityError
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.idea import IdeationProposal
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.store.base import GapRun, IdeaRun, SessionStore


class GapResult(BaseModel):
    run_id: str
    domain: str
    needs: list[UnmetNeed]
    discards: list[dict[str, str]]
    profile: ProfessionalProfile | None = None
    keep_findings: bool = False


class IdeaResult(BaseModel):
    run_id: str
    gap_run_id: str
    selected_need_titles: list[str]
    proposals: list[IdeationProposal]
    discards: list[dict[str, str]]


CouncilResult = GapResult | IdeaResult


async def save_gap_result(
    store: SessionStore | None,
    run_id: str,
    domain: str,
    needs: list[UnmetNeed],
    discards: Sequence[dict[str, str]] = (),
    profile: ProfessionalProfile | None = None,
    *,
    keep_findings: bool = False,
    timestamp: datetime | None = None,
) -> None:
    """Store a gap run's rejections, then the run itself, with its profile, when it found a need.

    This is the one place that stores the rejections of a gap council's
    second half. Both writes are safe to repeat for the same run.
    """
    if store is None:
        return
    ts = timestamp if timestamp is not None else datetime.now(UTC)
    if discards:
        await store.save_discards(run_id, "gap", list(discards), timestamp=ts)
    if needs:
        await store.save_gap_run(
            GapRun(
                run_id=run_id,
                timestamp=ts,
                needs=needs,
                domain=domain.strip().lower(),
                profile=profile,
                keep_findings=keep_findings,
            )
        )


async def apply_gap_completion(store: SessionStore, outcome: dict[str, Any]) -> None:
    """Materialise an already-committed gap completion record idempotently."""
    needs = [UnmetNeed.model_validate(n) for n in outcome["needs"]]
    raw_profile = outcome.get("profile")
    profile = None if raw_profile is None else ProfessionalProfile.model_validate(raw_profile)
    raw_ts = outcome.get("timestamp")
    ts = datetime.fromisoformat(raw_ts) if isinstance(raw_ts, str) and raw_ts else None
    await save_gap_result(
        store,
        outcome["run_id"],
        outcome["domain"],
        needs,
        outcome.get("discards", []),
        profile=profile,
        timestamp=ts,
        keep_findings=outcome.get("keep_findings") is True,
    )
    if not needs:
        await store.mark_empty_run(outcome["run_id"], "gap")


async def save_idea_result(
    store: SessionStore | None,
    run_id: str,
    gap_run_id: str,
    selected_need_titles: list[str],
    proposals: list[IdeationProposal],
    discards: Sequence[dict[str, str]],
    *,
    job_id: str = "",
    timestamp: datetime | None = None,
) -> None:
    """Store an ideation run's discards, then the run itself, with the job that made it, when
    it produced proposals."""
    if store is None:
        return
    ts = timestamp if timestamp is not None else datetime.now(UTC)
    await store.save_discards(run_id, "idea", list(discards), timestamp=ts)
    if proposals:
        await store.save_idea_run(
            IdeaRun(
                run_id=run_id,
                gap_run_id=gap_run_id,
                selected_need_titles=selected_need_titles,
                timestamp=ts,
                proposals=proposals,
                job_id=job_id,
            )
        )


async def apply_idea_completion(store: SessionStore, outcome: dict[str, Any]) -> None:
    """Materialise an already-committed ideation completion record idempotently."""
    proposals = [IdeationProposal.model_validate(p) for p in outcome["proposals"]]
    raw_ts = outcome.get("timestamp")
    ts = datetime.fromisoformat(raw_ts) if isinstance(raw_ts, str) and raw_ts else None
    await save_idea_result(
        store,
        outcome["run_id"],
        outcome["gap_run_id"],
        list(outcome["selected_need_titles"]),
        proposals,
        outcome.get("discards", []),
        job_id=outcome.get("job_id", ""),
        timestamp=ts,
    )
    if not proposals:
        await store.mark_empty_run(outcome["run_id"], "idea")


def read_result(stage: Literal["gap", "ideation"], result: dict[str, Any]) -> CouncilResult:
    """The result of a finished council run from its saved form."""
    model: type[GapResult] | type[IdeaResult] = GapResult if stage == "gap" else IdeaResult
    try:
        return model.model_validate(result)
    except ValidationError:
        raise CheckpointIntegrityError("The saved result of this run is damaged.") from None
