"""Who may ask for the explanation of which group, decided once and kept for the whole run.

Each run has a fixed number of places. A place is taken by one claim for one group, and it is
never given back. The claims are written once, so two processes of one run cannot both ask for
the same group and a repeated run cannot start again with new places.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from typing import Literal

from pydantic import PositiveInt, model_validator

from whitespace.agents._community_store import (
    CommunityStore,
    CouncilScope,
    Scoped,
    read_saved,
    save_first,
)
from whitespace.agents._graph_evidence import SavedModel
from whitespace.retrieval_errors import CheckpointIntegrityError

OutcomeStatus = Literal[
    "described",
    "no_evidence",
    "budget_exhausted",
    "deadline",
    "invalid_response",
    "generation_failed",
]


class DescriptionPolicy(SavedModel):
    """How many groups one council run, and one member of it, may have explained."""

    limit: PositiveInt = 12
    per_role: PositiveInt = 4

    @model_validator(mode="after")
    def _share_fits(self) -> DescriptionPolicy:
        if self.per_role > self.limit:
            raise ValueError(f"per_role ({self.per_role}) must not be above limit ({self.limit})")
        return self


class Outcome(SavedModel):
    """The explanation of a group and the facts that support it, or why there is none."""

    status: OutcomeStatus
    name: str = ""
    summary: str = ""
    facts: tuple[str, ...] = ()


class Claim(Scoped):
    """One place, taken by ``role`` for ``community`` until ``expires`` (UTC seconds)."""

    fingerprint: str
    place: int
    claim_id: str
    role: str
    community: str
    expires: float


class Result(Scoped):
    """How the one request of a claim ended."""

    claim_id: str
    completed: float
    outcome: Outcome


class _Policy(Scoped):
    policy: DescriptionPolicy


class Claims:
    """The places of one council run for one fixed set of groups."""

    def __init__(
        self,
        store: CommunityStore,
        scope: CouncilScope,
        fingerprint: str,
        policy: DescriptionPolicy,
    ) -> None:
        self._store = store
        self._scope = scope
        self._fingerprint = fingerprint
        self._given = policy
        self._policy: DescriptionPolicy | None = None
        self._taken: dict[int, Claim] = {}

    async def take(
        self, role: str, community: str, expires: float, admit: Callable[[], None]
    ) -> tuple[Claim, bool] | None:
        """The claim for ``community`` and whether it was taken now; ``None`` with no place left.

        An earlier claim is found before any limit is looked at. The first free place is never
        passed over, so two requests for one group meet at the same place. ``admit`` is called
        before a new claim is made, and can refuse it by raising.
        """
        policy = await self._saved_policy()
        own = 0
        for place in range(1, policy.limit + 1):
            claim = await self._at(place)
            if claim is None:
                if own >= policy.per_role:
                    return None
                admit()
                fresh = Claim(
                    scope=self._scope,
                    fingerprint=self._fingerprint,
                    place=place,
                    claim_id=secrets.token_hex(8),
                    role=role,
                    community=community,
                    expires=expires,
                )
                claim = self._checked(
                    await save_first(self._store, self._name(place), fresh), place
                )
                self._taken[place] = claim
                if claim.claim_id == fresh.claim_id:
                    return claim, True
            if claim.community == community:
                return claim, False
            own += claim.role == role
        return None

    async def save(self, claim: Claim, completed: float, outcome: Outcome) -> Outcome:
        """Save how the request of ``claim`` ended; return what is saved for it."""
        result = Result(
            scope=self._scope, claim_id=claim.claim_id, completed=completed, outcome=outcome
        )
        name = self._name(claim.place, "result")
        return self._usable(claim, await save_first(self._store, name, result))

    async def result(self, claim: Claim) -> Outcome | None:
        """How the request of ``claim`` ended, or ``None`` while nothing is saved for it."""
        name = self._name(claim.place, "result")
        saved = await read_saved(self._store, name, Result, self._scope)
        return None if saved is None else self._usable(claim, saved)

    async def _saved_policy(self) -> DescriptionPolicy:
        if self._policy is None:
            saved = await read_saved(self._store, "policy", _Policy, self._scope)
            if saved is None and await self._at(1) is not None:
                # Another process may have saved both between the two reads.
                saved = await read_saved(self._store, "policy", _Policy, self._scope)
                if saved is None:
                    raise CheckpointIntegrityError(
                        "The saved limit for group descriptions is missing."
                    )
            if saved is None:
                fresh = _Policy(scope=self._scope, policy=self._given)
                saved = await save_first(self._store, "policy", fresh)
            self._policy = saved.policy
        return self._policy

    async def _at(self, place: int) -> Claim | None:
        if place not in self._taken:
            claim = await read_saved(self._store, self._name(place), Claim, self._scope)
            if claim is None:
                return None
            self._taken[place] = self._checked(claim, place)
        return self._taken[place]

    def _checked(self, claim: Claim, place: int) -> Claim:
        if (claim.fingerprint, claim.place) != (self._fingerprint, place):
            raise CheckpointIntegrityError(
                "A saved group description does not match the knowledge graph."
            )
        return claim

    @staticmethod
    def _usable(claim: Claim, result: Result) -> Outcome:
        if result.claim_id != claim.claim_id:
            raise CheckpointIntegrityError("A saved group description belongs to another request.")
        return result.outcome if result.completed <= claim.expires else Outcome(status="deadline")

    def _name(self, place: int, part: str = "claim") -> str:
        return f"descriptions/{self._fingerprint}/{place}/{part}"
