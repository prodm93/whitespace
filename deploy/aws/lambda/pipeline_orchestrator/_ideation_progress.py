"""The saved input and search progress of an ideation call, in the checkpoints bucket.

Every object is written once, under ``retrieval/v1/ideation/<call>/`` of the job. The first
holds the input that the call works on. The others are in a folder named after a digest of
that input: one result per search, and one object per batch with the evidence so far. Each
names its owner, call and input, and an object that does not match is refused.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, TypeVar

import _stage_state
from pydantic import BaseModel, ConfigDict

from whitespace.agents._ideation_briefs import SearchPlan
from whitespace.agents._ideation_evidence import EvidenceSoFar
from whitespace.agents._ideation_results import BriefResult
from whitespace.retrieval_errors import CheckpointIntegrityError
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.profile import ProfessionalProfile

M = TypeVar("M", bound=BaseModel)

_DAMAGED = "The saved search progress for this run is damaged or incomplete."


class CallInput(BaseModel):
    """What one ideation call works on, fixed before its first search."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    owner: str
    call: str
    fresh_start: bool
    needs: tuple[UnmetNeed, ...]
    profile: ProfessionalProfile
    plan: SearchPlan


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode("utf-8")).hexdigest()


def _folder(call: str) -> str:
    return f"retrieval/v1/ideation/{call}"


async def _read(job_id: str, name: str) -> Any:
    """The object, or ``None`` when it was never written."""
    if not await _stage_state._head_exists(job_id, name):
        return None
    try:
        return await _stage_state._get(job_id, name)
    except ValueError:
        raise CheckpointIntegrityError(_DAMAGED) from None


async def save_input(
    job_id: str,
    call: str,
    needs: list[UnmetNeed],
    profile: ProfessionalProfile,
    plan: SearchPlan,
    *,
    fresh_start: bool,
) -> CallInput:
    """Fix the input of the call; an input saved earlier is kept and returned."""
    value = CallInput(
        owner=_stage_state.current_owner(),
        call=call,
        fresh_start=fresh_start,
        needs=tuple(needs),
        profile=profile,
        plan=plan,
    )
    body = value.model_dump(mode="json")
    sealed = {"digest": _digest(body), "input": body}
    _, created = await _stage_state._put(job_id, f"{_folder(call)}/input.json", sealed)
    return value if created else (await load_progress_of(job_id, call)).input


async def load_progress_of(job_id: str, call: str) -> SavedProgress:
    """The saved progress of a call whose input was fixed."""
    saved = await _read(job_id, f"{_folder(call)}/input.json")
    try:
        value, digest = CallInput.model_validate(saved["input"]), _digest(saved["input"])
        intact = saved["digest"] == digest
    except (KeyError, TypeError, ValueError):
        raise CheckpointIntegrityError(_DAMAGED) from None
    if not intact or (value.owner, value.call) != (_stage_state.current_owner(), call):
        raise CheckpointIntegrityError(_DAMAGED)
    return SavedProgress(job_id, value, digest)


class SavedProgress:
    """The results and batches of one call. The first write of an object is the one kept."""

    def __init__(self, job_id: str, value: CallInput, digest: str) -> None:
        self.input = value
        self._job_id = job_id
        self._labels = {"owner": value.owner, "call": value.call, "input": digest}
        self._folder = f"{_folder(value.call)}/{digest[:16]}"

    async def committed(self, start: int) -> EvidenceSoFar | None:
        return await self._load(f"range-{start}.json", start, EvidenceSoFar)

    async def result(self, index: int) -> BriefResult | None:
        return await self._load(f"result-{index}.json", index, BriefResult)

    async def save_result(self, index: int, result: BriefResult) -> BriefResult:
        return await self._save(f"result-{index}.json", index, result)

    async def commit(self, start: int, evidence: EvidenceSoFar) -> EvidenceSoFar:
        return await self._save(f"range-{start}.json", start, evidence)

    async def _load(self, name: str, at: int, model: type[M]) -> M | None:
        saved = await _read(self._job_id, f"{self._folder}/{name}")
        if saved is None:
            return None
        try:
            if {key: saved[key] for key in (*self._labels, "at")} != {**self._labels, "at": at}:
                raise CheckpointIntegrityError(_DAMAGED)
            return model.model_validate(saved["body"])
        except (KeyError, TypeError, ValueError):
            raise CheckpointIntegrityError(_DAMAGED) from None

    async def _save(self, name: str, at: int, body: M) -> M:
        sealed = {**self._labels, "at": at, "body": body.model_dump(mode="json")}
        _, created = await _stage_state._put(self._job_id, f"{self._folder}/{name}", sealed)
        if created:
            return body
        kept = await self._load(name, at, type(body))
        if kept is None:
            raise CheckpointIntegrityError(_DAMAGED)
        return kept
