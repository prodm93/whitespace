"""Bind a request to its own staged documents or the saved run it names."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from whitespace.agents._orchestrator_session import AnalysisSession
from whitespace.agents._selection import SAVED_RUN_CHANGED
from whitespace.schemas.question import UserAnswer

if TYPE_CHECKING:
    from whitespace.api.state import AppState
    from whitespace.schemas.profile import ProfessionalProfile
    from whitespace.store.base import GapRun


@dataclass(frozen=True)
class StagedInputs:
    profile: ProfessionalProfile | None
    profile_paths: list[str]
    domain: str
    doc_paths: list[str]
    keep_findings: bool
    generation: int
    profile_generation: int
    consumed: bool
    consumed_run_id: str | None
    has_upload: bool
    query_only: bool

    @classmethod
    def capture(cls, state: AppState, *, query_only: bool) -> StagedInputs:
        """Capture the documents and their ownership before awaiting the store."""
        from whitespace.api.state import ProfileNotReady

        try:
            profile = state.get_profile()
        except ProfileNotReady:
            profile = None
        domain, docs, keep = state.get_pending_ingest()
        return cls(
            profile=profile,
            profile_paths=state.get_profile_paths(),
            domain=domain,
            doc_paths=list(docs),
            keep_findings=keep,
            generation=state.ingest_generation(),
            profile_generation=state.profile_generation,
            consumed=state.is_ingest_consumed(),
            consumed_run_id=state.consumed_run_id,
            has_upload=state.ingest_job_id is not None,
            query_only=query_only,
        )


def answers_from_payload(raw: list[dict[str, Any]] | None) -> list[UserAnswer] | None:
    """The submitted answers; ``None`` means no submission. A blank answer is skipped."""
    if raw is None:
        return None
    answers: list[UserAnswer] = []
    for entry in raw:
        answer = str(entry.get("answer") or "")
        if entry.get("skipped") or not answer.strip():
            answers.append(UserAnswer(question_id=str(entry["question_id"]), status="skipped"))
        else:
            answers.append(
                UserAnswer(question_id=str(entry["question_id"]), status="answered", answer=answer)
            )
    return answers


def bind_request(
    job_id: str, payload: dict[str, Any], staged: StagedInputs, gap_run: GapRun | None
) -> AnalysisSession | str:
    """Return a job-local session or the reason the request cannot use these inputs."""
    expected = payload.get("gap_run_id")
    profile, profile_paths = staged.profile, staged.profile_paths
    domain, doc_paths = staged.domain, staged.doc_paths
    keep_findings = staged.keep_findings
    ingest_generation: int | None = staged.generation
    if expected and (gap_run is None or gap_run.run_id != expected):
        return SAVED_RUN_CHANGED
    if profile is None and not profile_paths and gap_run is not None:
        profile = gap_run.profile
    fresh_start = bool(payload.get("fresh_start", False))
    selected_titles = list(payload.get("selected_titles", []))
    question_answers = answers_from_payload(payload.get("question_answers"))
    answers_submitted = bool(question_answers)
    is_followup = bool(selected_titles or question_answers is not None)
    unconsumed_ingest = (not staged.consumed) and bool(domain or doc_paths or profile_paths)
    gap_requested = fresh_start if is_followup else (fresh_start or unconsumed_ingest)
    selection_only = bool(selected_titles) and not gap_requested
    if expected and fresh_start and staged.has_upload and not staged.consumed:
        return "New documents are pending. Complete that upload before starting again."
    if (selection_only or expected) and gap_run is not None:
        profile = gap_run.profile
        domain = gap_run.domain or ""
        if selection_only or staged.consumed_run_id != expected:
            profile_paths, doc_paths = [], []
            keep_findings = False
            ingest_generation = None
        if fresh_start and expected:
            keep_findings = payload.get("keep_findings", gap_run.keep_findings) is True
    return AnalysisSession(
        profile=profile,
        profile_paths=profile_paths,
        domain=domain,
        doc_paths=doc_paths,
        keep_findings=keep_findings,
        retention_confirmed=bool(expected or staged.has_upload),
        run_id=job_id,
        gap_run_id=gap_run.run_id if gap_run is not None else "",
        fresh_start=fresh_start,
        needs=list(gap_run.needs) if gap_run is not None else [],
        needs_rehydrated=bool(gap_run and gap_run.needs),
        gap_requested=gap_requested,
        selection_only=selection_only,
        query_only=staged.query_only,
        answers_submitted=answers_submitted,
        ingest_generation=ingest_generation,
        profile_generation=staged.profile_generation,
        user_selected_titles=selected_titles,
        ask_questions=payload.get("ask_questions") is not False,
        question_answers=question_answers,
    )
