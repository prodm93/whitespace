"""Session dataclass, write-through protocol, and result type for the orchestrator."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.idea import IdeationProposal
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.schemas.question import QuestionRecord, UserAnswer


class _StateWriter(Protocol):
    """Structural protocol for write-through to the process-wide app state."""

    def set_profile(self, profile: ProfessionalProfile) -> None: ...

    def set_pending_ingest(
        self, domain: str, doc_paths: list[str], keep_findings: bool
    ) -> None: ...


@runtime_checkable
class _VersionedStateWriter(Protocol):
    """Optional write-through protocol supporting generation-checked staging."""

    profile_generation: int

    def ingest_generation(self) -> int: ...

    def stage_if_current(
        self,
        domain: str,
        doc_paths: list[str],
        keep_findings: bool,
        expected_generation: int,
    ) -> int | None: ...


@dataclass
class AnalysisSession:
    """What the orchestrator knows and produces across one job."""

    profile: ProfessionalProfile | None = None
    profile_paths: list[str] = field(default_factory=list)
    domain: str = ""
    doc_paths: list[str] = field(default_factory=list)
    keep_findings: bool = False
    retention_confirmed: bool = False
    run_id: str = ""
    gap_run_id: str = ""
    fresh_start: bool = False
    needs: list[UnmetNeed] = field(default_factory=list)
    user_selected_titles: list[str] = field(default_factory=list)
    proposals: list[IdeationProposal] = field(default_factory=list)
    ideation_calls: int = 0
    blocked_reason: str | None = None
    ask_questions: bool = False
    question_answers: list[UserAnswer] | None = None
    pending_questions: list[QuestionRecord] = field(default_factory=list)
    pending_stage: str = ""
    fresh_pause_checked: bool = False
    needs_rehydrated: bool = False
    gap_requested: bool | None = None
    query_only: bool = False
    selection_only: bool = False
    answers_submitted: bool = False
    answers_applied: bool = False
    ingest_generation: int | None = None
    profile_generation: int | None = None
    analysed_generation: int | None = None
    gap_analysis_ran: bool = False
    query_answered: bool = False
    ideation_ran: bool = False
    limit_reached: bool = False

    def format_status(self) -> str:
        status = format_analysis_status(
            has_profile=self.profile is not None,
            profile_count=len(self.profile_paths),
            domain=self.domain,
            keep_findings=self.keep_findings,
            document_count=len(self.doc_paths),
            titles=[n.title for n in self.needs],
            selected=self.user_selected_titles,
            proposal_count=len(self.proposals),
        )
        return (
            f"{status}\n"
            f"questions waiting for the user: {len(self.pending_questions)}\n"
            f"answers ready to submit: {len(self.question_answers or [])}"
        )

    def mode_refusal(self, *, allow_selection: bool = False) -> str | None:
        if self.query_only:
            self.blocked_reason = "Specify the upload or saved run to analyse."
            return self.blocked_reason
        if self.answers_applied:
            return "The paused stage has completed. Stop and report."
        if self.answers_submitted:
            return "Submitted answers must be applied first. Call submit_question_answers."
        if not allow_selection and self.selection_only:
            return "Cannot run this action on a selection-only request. Call run_ideation."
        return None


def format_analysis_status(
    *,
    has_profile: bool,
    profile_count: int,
    domain: str,
    keep_findings: bool,
    document_count: int,
    titles: list[str],
    selected: list[str],
    proposal_count: int,
    use_ids: bool = False,
) -> str:
    hint = " (use these IDs as selected_titles)" if use_ids else ""
    return (
        f"profile: {'ready' if has_profile else 'MISSING'}\n"
        f"profile paths staged: {profile_count}\n"
        f"domain: {domain or 'not staged'}\n"
        f"keep_findings: {keep_findings}\n"
        f"domain docs staged: {document_count}\n"
        f"gap results: {titles or 'none yet'}\n"
        f"user-selected gaps: {selected or 'none'}{hint}\n"
        f"proposals: {proposal_count}"
    )


def resolve_outcome(
    *,
    has_pending_questions: bool,
    has_proposals: bool,
    has_fresh_needs: bool,
    blocked_reason: str | None,
    needs_rehydrated: bool,
    gap_requested: bool,
    ideation_requested: bool,
    gap_analysis_ran: bool,
    ideation_ran: bool,
    query_answered: bool,
    limit_reached: bool,
    answers_submitted: bool = False,
    answers_applied: bool = False,
) -> tuple[str, str | None]:
    """Compute ``(status, reason)`` identically for BYOK and SaaS orchestrator runs."""
    if has_pending_questions:
        return "awaiting_answers", blocked_reason
    if answers_submitted and not answers_applied:
        reason = blocked_reason or (
            "Analysis reached the tool call limit without completing."
            if limit_reached
            else "Submitted answers were not applied."
        )
        return "blocked", reason
    if has_proposals:
        return "done", blocked_reason
    if blocked_reason:
        return "blocked", blocked_reason
    unfulfilled_ideation = ideation_requested and not ideation_ran
    if unfulfilled_ideation:
        reason = (
            "Analysis reached the tool call limit without completing."
            if limit_reached
            else "Analysis did not complete."
        )
        return "blocked", reason
    if has_fresh_needs:
        return "awaiting_selection", None
    unfulfilled_gap = gap_requested and not gap_analysis_ran
    completed_any = gap_analysis_ran or ideation_ran or query_answered or answers_applied
    if unfulfilled_gap:
        reason = (
            "Analysis reached the tool call limit without completing."
            if limit_reached
            else "Analysis did not complete."
        )
        return "blocked", reason
    if limit_reached and not completed_any:
        return "blocked", "Analysis reached the tool call limit without completing."
    if needs_rehydrated and not completed_any:
        return "blocked", "Analysis did not complete."
    return "done", None


@dataclass
class OrchestratorResult:
    """Output of one orchestrator job."""

    status: str
    needs: list[UnmetNeed]
    proposals: list[IdeationProposal]
    reason: str | None = None
    questions: list[QuestionRecord] = field(default_factory=list)
    stage: str = ""
