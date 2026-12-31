"""One council member's exploration of the graph, inside the time that the whole council has."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from whitespace.agents._graph_actions import GraphActions
from whitespace.agents._role_evidence import Ending, RoleEvidence
from whitespace.agents._tool_loop import TerminalToolError, run_tool_loop
from whitespace.models.dispatch_guard import DispatchGuard
from whitespace.models.router import ModelRouter
from whitespace.retrieval_errors import (
    ExplorationDispatchStopped,
    ModelInputTooLong,
    RetrievalFatalError,
)

logger = logging.getLogger(__name__)

MAX_ACTIONS = 8
_SECONDS = 90.0
_SHARE = 0.2
_GRACE_SECONDS = 1.0


def exploration_guard(
    work_left: float | None = None, *, clock: Callable[[], float] = time.monotonic
) -> DispatchGuard:
    """The one time limit of all members: 90 seconds, or a fifth of ``work_left`` if less."""
    seconds = _SECONDS if work_left is None else min(_SECONDS, _SHARE * max(0.0, work_left))
    return DispatchGuard(clock() + seconds, clock=clock)


@dataclass(frozen=True, slots=True)
class ExplorationSession:
    """The private tools of one member and the time limit it shares with the others."""

    actions: GraphActions
    guard: DispatchGuard


@dataclass(frozen=True, slots=True)
class Explored:
    """What the member saw, and its closing words when it stopped by itself."""

    evidence: RoleEvidence
    closing: str = ""


async def explore(
    router: ModelRouter,
    session: ExplorationSession,
    *,
    role: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.0,
) -> Explored:
    """Let the member use its tools until it stops, reaches a limit or runs out of time.

    What it saw before the end is always returned. Only a fatal retrieval error and a
    cancellation of the caller are raised.
    """
    closing: list[str] = []
    capped: list[Ending] = []
    work = asyncio.ensure_future(
        run_tool_loop(
            router,
            role=role,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            toolkit=session.actions,
            max_tool_calls=MAX_ACTIONS,
            temperature=temperature,
            guard=session.guard,
            on_turn=session.actions.begin_turn,
            on_close=closing.append,
            on_limit_reached=lambda: capped.append("cap"),
        )
    )
    try:
        await asyncio.wait({work}, timeout=session.guard.remaining())
        ended = _ending(work, capped[0] if capped else "finished", role)
        evidence = session.actions.close(ended)
    finally:
        if not work.done():
            session.actions.close("deadline")
            session.guard.cancel()
            work.cancel()
    if not work.done():
        await asyncio.wait({work}, timeout=_GRACE_SECONDS)
    logger.info("Exploration of %s ended: %s", role, ended)
    return Explored(evidence, closing[0] if closing and ended == "finished" else "")


def _ending(work: asyncio.Future[str], completed: Ending, role: str) -> Ending:
    """How the finished or overdue ``work`` ended; a fatal retrieval error is raised.

    Work that ended without an error ended as ``completed``.
    """
    if not work.done():
        return "deadline"
    error = work.exception()
    if error is None:
        return completed
    cause = error.__cause__ if isinstance(error, TerminalToolError) else error
    if isinstance(cause, RetrievalFatalError):
        raise cause
    if isinstance(cause, ExplorationDispatchStopped):
        return "deadline"
    if isinstance(cause, ModelInputTooLong):
        return "length"
    logger.warning("Exploration of %s broke off (%s)", role, type(cause).__name__)
    return "failed"
