from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.idea import IdeationProposal
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.schemas.question import QuestionRecord
from whitespace.schemas.research import RawFinding


class GapRun(BaseModel):
    run_id: str = Field(..., description="Unique identifier for this gap analysis run")
    timestamp: datetime = Field(..., description="When the run completed")
    keep_findings: bool = False
    needs: list[UnmetNeed] = Field(default_factory=list)
    domain: str | None = Field(default=None, description="Normalised domain string for this run")
    profile: ProfessionalProfile | None = Field(
        default=None, description="The profile the run was made with"
    )


class IdeaRun(BaseModel):
    run_id: str = Field(..., description="Unique identifier for this ideation run")
    gap_run_id: str = Field(..., description="The gap run these ideas were generated from")
    selected_need_titles: list[str] = Field(
        default_factory=list,
        description="Titles of the needs the user selected for ideation",
    )
    timestamp: datetime = Field(..., description="When the run completed")
    proposals: list[IdeationProposal] = Field(default_factory=list)
    job_id: str = Field(
        default="", description="The job whose call made this run; empty for older runs"
    )


class PendingPause(BaseModel):
    pause_id: str
    job_id: str
    thread_id: str
    stage: Literal["gap", "ideation"]
    questions: list[QuestionRecord] = Field(min_length=1)
    created_at: datetime
    computed: bool = False
    saved_job_id: str = ""
    # The gap run that the proposals belong to; None for a gap analysis or an older row.
    gap_run_id: str | None = None


class SessionStore(ABC):
    @abstractmethod
    async def save_gap_run(self, run: GapRun) -> None: ...

    @abstractmethod
    async def save_idea_run(self, run: IdeaRun) -> None: ...

    @abstractmethod
    async def list_gap_runs(self) -> list[GapRun]: ...

    @abstractmethod
    async def list_idea_runs(
        self,
        gap_run_id: str | None = None,
        *,
        job_id: str | None = None,
    ) -> list[IdeaRun]: ...

    @abstractmethod
    async def get_gap_run(self, run_id: str) -> GapRun | None: ...

    @abstractmethod
    async def get_idea_run(self, run_id: str) -> IdeaRun | None: ...

    @abstractmethod
    async def get_all_previous_needs(self) -> list[UnmetNeed]: ...

    @abstractmethod
    async def get_all_previous_proposals(self) -> list[IdeationProposal]: ...

    async def save_raw_findings(self, run_id: str, findings: list[RawFinding]) -> None:
        """Persist dated research findings. Default: no-op (opt-in feature)."""
        return None

    async def list_raw_findings(self, run_id: str | None = None) -> list[RawFinding]:
        """Return stored findings, newest first. Default: none."""
        return []

    async def get_latest_gap_run(self) -> GapRun | None:
        """Most recent gap run, for selection resolution and rerun memory."""
        runs = await self.list_gap_runs()
        return runs[0] if runs else None

    async def save_discards(
        self,
        run_id: str,
        kind: str,
        items: list[dict[str, str]],
        *,
        timestamp: datetime | None = None,
    ) -> None:
        """Persist candidates discarded for grounded reasons (critic kills,
        novelty duplicates) so reruns never resurrect them. Default: no-op."""
        return None

    async def list_discards(self, kind: str | None = None) -> list[dict[str, str]]:
        """Return discarded candidates ({title, description, reason, kind, domain})."""
        return []

    async def save_question_records(self, records: list[QuestionRecord]) -> None:
        return None

    async def list_question_records(self, limit: int | None = None) -> list[QuestionRecord]:
        return []

    async def update_question_record(self, question_id: str, **fields: Any) -> None:
        return None

    async def save_pending_pause(self, pause: PendingPause) -> None:
        return None

    async def get_pending_pause(self) -> PendingPause | None:
        return None

    async def delete_pending_pause(self, pause_id: str) -> None:
        return None

    async def mark_empty_run(self, run_id: str, kind: Literal["gap", "idea"]) -> None:
        """Record that a finish stage completed with no output, so retries do not re-run it."""
        return None

    async def is_empty_run(self, run_id: str, kind: Literal["gap", "idea"]) -> bool:
        """Whether ``run_id`` already finished with no output for ``kind``."""
        return False

    async def save_run_completion(
        self, run_id: str, kind: Literal["gap", "idea"], payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Persist one immutable completion outcome for ``(kind, run_id)`` and return the winner."""
        return payload

    async def get_run_completion(
        self, run_id: str, kind: Literal["gap", "idea"]
    ) -> dict[str, Any] | None:
        """Return the immutable completion outcome for ``(kind, run_id)``, or None."""
        return None
