"""Ideation as two stages that take and return JSON, so each can be one saved step."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from whitespace.orchestration._ideation_council_state import (
    build_initial_ideation_state,
    dump_ideation_state,
    load_ideation_state,
)
from whitespace.orchestration._run_records import apply_idea_completion
from whitespace.orchestration.ideation_council_graph import IdeationCouncilGraph
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.store.base import SessionStore


class IdeationStages:
    """The ideation council's first half, then its second half and the save."""

    def __init__(
        self,
        council: IdeationCouncilGraph,
        store: SessionStore | None,
        context_for: Callable[[bool], Awaitable[str]],
    ) -> None:
        self._council = council
        self._store = store
        self._context_for = context_for

    async def first(
        self,
        selected_needs: list[UnmetNeed],
        profile: ProfessionalProfile,
        *,
        fresh_start: bool,
    ) -> dict[str, Any]:
        """Ideas for the selected needs, novelty-checked, with questions off."""
        initial = build_initial_ideation_state(
            selected_needs,
            profile,
            await self._context_for(fresh_start),
            run_id="",
            gap_run_id="",
            domain="",
            questions_enabled=False,
            prior_idea_texts=[],
        )
        return dump_ideation_state(await self._council.run_first_half(initial))

    async def finish(
        self, state: dict[str, Any], *, run_id: str, gap_run_id: str, job_id: str
    ) -> dict[str, Any]:
        """Critique, revision and write-up, then persist one immutable outcome and its rows.

        A run already committed under ``run_id`` recovers its committed outcome and replays any
        unfinished row writes without re-running the council's second half."""
        if self._store is not None:
            completed = await self._store.get_run_completion(run_id, "idea")
            if completed is not None:
                await apply_idea_completion(self._store, completed)
                return {"proposals": completed["proposals"]}
            saved = await self._store.get_idea_run(run_id)
            if saved is not None:
                return {"proposals": [p.model_dump(mode="json") for p in saved.proposals]}
            if await self._store.is_empty_run(run_id, "idea"):
                return {"proposals": []}
        proposals, discards = await self._council.run_second_half(load_ideation_state(state))
        outcome: dict[str, Any] = {
            "run_id": run_id,
            "gap_run_id": gap_run_id,
            "timestamp": datetime.now(UTC).isoformat(),
            "selected_need_titles": [need["title"] for need in state["selected_needs"]],
            "proposals": [p.model_dump(mode="json") for p in proposals],
            "discards": list(discards),
            "job_id": job_id,
        }
        if self._store is not None:
            outcome = await self._store.save_run_completion(run_id, "idea", outcome)
            await apply_idea_completion(self._store, outcome)
        return {"proposals": outcome["proposals"]}
