"""What the members of a council run explore the graph with."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager

from whitespace.agents._council_exploration import ExplorationSession
from whitespace.agents._council_explorer import CouncilExploration, CouncilExplorer


async def local_exploration(
    explorer: CouncilExplorer | None, council: str, run_id: str
) -> CouncilExploration | None:
    """The exploration of a run that has no saved groups; the graph is grouped now."""
    return await explorer.in_memory(council, run_id, council) if explorer is not None else None


@asynccontextmanager
async def member_sessions(
    exploration: CouncilExploration | None,
    roles: Sequence[str],
    letter: str,
    known: Mapping[str, str] | None = None,
) -> AsyncIterator[dict[str, ExplorationSession]]:
    """The session of each role, under the codes ``letter`` 1, 2 and so on.

    ``known`` maps the IDs of facts that all members were given to their keys.
    """
    if exploration is None:
        yield {}
        return
    codes = {role: f"{letter}{number}" for number, role in enumerate(roles, 1)}
    async with exploration.sessions(list(codes.values()), known) as sessions:
        yield {role: sessions[code] for role, code in codes.items()}
