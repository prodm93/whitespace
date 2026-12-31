"""Explains one group of entities when a council member asks, once for the whole council."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Callable

from whitespace.agents._community_claims import Claim, Claims, DescriptionPolicy, Outcome
from whitespace.agents._community_request import request_for, usable
from whitespace.agents._community_store import CommunityStore, CouncilScope
from whitespace.models.dispatch_guard import DispatchGuard
from whitespace.models.router import ModelRouter
from whitespace.retrieval_errors import ExplorationDispatchStopped
from whitespace.timebox import TimeBoxExceeded, within
from whitespace.tools.graph._communities import Community, CommunityIndex

logger = logging.getLogger(__name__)

_SECONDS = 10.0
_POLL_SECONDS = 0.25


class CommunityDescriptions:
    """The explanations of one council run, shared by all its members.

    ``clock`` gives UTC seconds, which the claims are saved with. ``counts`` has how the calls
    of the members ended and, for each request sent to the model, whether it was completed,
    failed, or was given up with its billing unknown.
    """

    def __init__(
        self,
        router: ModelRouter,
        index: CommunityIndex,
        store: CommunityStore,
        scope: CouncilScope,
        policy: DescriptionPolicy,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._router = router
        self._index = index
        self._claims = Claims(store, scope, index.fingerprint, policy)
        self._clock = clock
        self._lock = asyncio.Lock()
        self._work: dict[str, asyncio.Task[Outcome]] = {}
        self._closed = False
        self.counts: Counter[str] = Counter()

    async def describe(self, role: str, community: Community, guard: DispatchGuard) -> Outcome:
        """The explanation of ``community``, or why there is none, within ten seconds.

        The request goes on for the other members when this caller is cancelled. A failure of
        the store and damaged saved data are raised.
        """
        self.counts["requested"] += 1
        if not community.links:
            return self._ended(Outcome(status="no_evidence"))
        guard = guard.after(_SECONDS)
        try:
            async with asyncio.timeout(guard.remaining()):
                work = await self._shared(role, community, guard)
        except (TimeoutError, ExplorationDispatchStopped):
            return self._ended(Outcome(status="deadline"))
        if work is None:
            return self._ended(Outcome(status="budget_exhausted"))
        await asyncio.wait({work}, timeout=guard.remaining())
        if not work.done() or work.cancelled():
            return self._ended(Outcome(status="deadline"))
        return self._ended(work.result())

    async def close(self) -> None:
        """Stop what still runs. A later answer is not used."""
        self._closed = True
        for work in self._work.values():
            work.cancel()
        for result in await asyncio.gather(*self._work.values(), return_exceptions=True):
            if isinstance(result, Exception):
                logger.warning("A description was not saved (%s)", type(result).__name__)
        logger.info("Descriptions of groups: %s", dict(sorted(self.counts.items())))

    async def _shared(
        self, role: str, community: Community, guard: DispatchGuard
    ) -> asyncio.Task[Outcome] | None:
        """The one piece of work for ``community``; ``None`` when no place is left for it."""
        async with self._lock:
            work = self._work.get(community.id)
            if work is not None:
                self.counts["shared"] += 1
                return work
            expires = self._clock() + guard.remaining()
            if self._closed:
                raise ExplorationDispatchStopped("The council has ended")
            taken = await self._claims.take(role, community.id, expires, guard.check)
            if taken is None:
                return None
            claim, new = taken
            self.counts["reserved" if new else "shared"] += 1
            task = self._ask(claim, community, guard) if new else self._follow(claim)
            self._work[community.id] = asyncio.create_task(task)
            return self._work[community.id]

    async def _ask(self, claim: Claim, community: Community, guard: DispatchGuard) -> Outcome:
        outcome = await self._answer(community, guard)
        completed = self._clock()
        if completed > claim.expires:
            outcome = Outcome(status="deadline")
        return await self._claims.save(claim, completed, outcome)

    async def _follow(self, claim: Claim) -> Outcome:
        """The result of a request that another process or an earlier attempt has made."""
        while (outcome := await self._claims.result(claim)) is None:
            if self._clock() >= claim.expires:
                self.counts["expired"] += 1
                return Outcome(status="deadline")
            await asyncio.sleep(_POLL_SECONDS)
        return outcome

    async def _answer(self, community: Community, guard: DispatchGuard) -> Outcome:
        messages, facts = request_for(community, self._index)
        try:
            guard.check()
        except ExplorationDispatchStopped:
            return Outcome(status="deadline")
        started = time.monotonic()
        self.counts["dispatched"] += 1
        ended = "billing_unknown"
        try:
            call = self._router.call(
                role="generator",
                messages=messages,
                response_format={"type": "json_object"},
                guard=guard,
            )
            answer = await within(call, guard.remaining(), grace=0.5)
            ended = "completed"
        except (ExplorationDispatchStopped, TimeBoxExceeded, TimeoutError):
            return Outcome(status="deadline")
        except RuntimeError as error:
            logger.warning("The description of a group failed (%s)", type(error).__name__)
            ended = "failed"
            return Outcome(status="generation_failed")
        finally:
            self.counts[ended] += 1
            self.counts["milliseconds"] += int((time.monotonic() - started) * 1000)
        for name in ("input_tokens", "output_tokens"):
            self.counts[name] += int(answer.get(name) or 0)
        return usable(answer.get("content"), facts)

    def _ended(self, outcome: Outcome) -> Outcome:
        self.counts[outcome.status] += 1
        return outcome
