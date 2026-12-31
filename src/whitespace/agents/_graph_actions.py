"""Knowledge-graph exploration actions exposed to agents as tools.

Judgment-free: which action to call, with what query, and when to stop is entirely the
calling agent's decision. Each instance belongs to one council member in one run. It keeps
what that member has seen, so handles and citation keys of others mean nothing to it.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Mapping
from typing import Any

from whitespace.agents._community_actions import CommunityActions, CouncilCommunities
from whitespace.agents._council_reads import CouncilReads
from whitespace.agents._evidence_text import quoted
from whitespace.agents._graph_action_inputs import (
    COMMUNITY_TOOLS,
    DEFINITIONS,
    Describe,
    Inspect,
    InvalidAction,
    Read,
    Search,
    Words,
    parse,
)
from whitespace.agents._graph_results import NO_MATCH, GraphResults, Show
from whitespace.agents._role_evidence import Ending, RoleEvidence
from whitespace.agents._role_ledger import RoleLedger
from whitespace.agents._tool_loop import TerminalToolError
from whitespace.config import Config
from whitespace.models.dispatch_guard import DispatchGuard
from whitespace.retrieval_errors import (
    CouncilReadError,
    ExplorationDispatchStopped,
    RetrievalFatalError,
)
from whitespace.timebox import TimeBoxExceeded, on_time
from whitespace.tools.graph_tools import GraphTools

logger = logging.getLogger(__name__)

_ACTION_SECONDS = 15.0
_GRACE_SECONDS = 0.5
_NO_FACTS = "No fact is stored at this entity."


class GraphActions:
    """The graph tools of one council member. ``guard`` is the time limit of the whole council."""

    def __init__(
        self,
        config: Config,
        graph_tools: GraphTools,
        *,
        code: str = "G0",
        guard: DispatchGuard | None = None,
        communities: CouncilCommunities | None = None,
        known: Mapping[str, str] | None = None,
    ) -> None:
        self._tools = graph_tools
        self._owner = config.graphiti_namespace
        self._ledger = RoleLedger(code, known)
        self._results = GraphResults(self._ledger)
        self._guard = guard
        self._closed = False
        self._communities = communities

    def begin_turn(self) -> None:
        self._ledger.begin_turn()

    def tool_definitions(self) -> list[dict[str, Any]]:
        with_groups = self._communities is not None
        return [t for t in DEFINITIONS if with_groups or t["name"] not in COMMUNITY_TOOLS]

    def close(self, ended: Ending) -> RoleEvidence:
        """Stop recording and return what was seen; a result that comes later is dropped."""
        self._closed = True
        return self._ledger.evidence(ended)

    async def dispatch(self, name: str, arguments: Any) -> str:
        """Run one call. Every outcome is recorded; only a fatal error or the end of the time
        ends the exploration."""
        ends = time.monotonic() + self._seconds()
        try:
            action = parse(name, arguments)
            show = await on_time(self._read(name, action, ends), ends, grace=_GRACE_SECONDS)
        except InvalidAction as error:
            self._ledger.note(_known(name), "invalid_action")
            return f"invalid_action: {error}"
        except (CouncilReadError, TimeBoxExceeded, TimeoutError) as error:
            self._seconds()
            logger.warning("Graph tool %s gave no result (%s)", name, type(error).__name__)
            self._ledger.note(name, "unavailable")
            return "unavailable: the graph could not be read, so nothing is known. Try another way."
        except RetrievalFatalError as error:
            raise TerminalToolError("The graph tools must stop") from error
        self._seconds()
        return show()

    def _seconds(self) -> float:
        """The time for one call; ends the exploration when none is left."""
        left = _ACTION_SECONDS if self._guard is None else self._guard.remaining()
        if self._closed or left <= 0:
            raise TerminalToolError("No time is left") from ExplorationDispatchStopped("late")
        return min(_ACTION_SECONDS, left)

    async def _read(self, name: str, action: Any, ends: float) -> Show:
        def check() -> None:
            self._seconds()
            if time.monotonic() >= ends:
                raise TimeBoxExceeded("The action timed out")

        reads = CouncilReads(self._tools, self._owner, check=check)
        check()
        match action:
            case Describe():
                guard = self._guard or DispatchGuard(math.inf)
                return await self._groups(reads).describe(name, action.community, guard)
            case Words() if name == "search_communities":
                return await self._groups(reads).search(name, action.query)
            case Words():
                return self._results.sources(name, action.query, await reads.sources(action.query))
            case Read():
                source = await reads.source(self._ledger.resolve("source", action.source))
                return self._results.sources(name, "", [source])
            case Inspect():
                return await self._inspect(name, action, reads)
            case Search() if name == "list_entities":
                nodes = await reads.entities(action.query, self._center(action))
                return self._results.entities(name, action.query, nodes)
            case _:
                facts = await reads.facts(action.query, self._center(action))
                return self._results.facts(name, action.query, facts, NO_MATCH)

    async def _inspect(self, name: str, action: Inspect, reads: CouncilReads) -> Show:
        if action.entity is not None:
            facts = await reads.facts_at(self._ledger.resolve("entity", action.entity))
            return self._results.facts(name, "", facts, _NO_FACTS)
        asked = action.entity_name or ""
        match = await reads.match(asked)
        if match is None:
            return self._results.empty(name, asked, NO_MATCH)
        node, more = match
        others = "the shortest of several names that contain it" if more else "the only match"
        chosen = f"Chosen: {quoted(node.name[:120])}, {others}.\n"
        return self._results.facts(name, asked, await reads.facts_at(node.id), _NO_FACTS, chosen)

    def _groups(self, reads: CouncilReads) -> CommunityActions:
        if self._communities is None:
            raise InvalidAction("There is no tool with that name.")
        return CommunityActions(self._communities, reads, self._ledger)

    def _center(self, action: Search) -> str | None:
        return None if action.center is None else self._ledger.resolve("entity", action.center)


def _known(name: str) -> str:
    """The tool's name, or a fixed word for a name that the model made up."""
    return name if any(tool["name"] == name for tool in DEFINITIONS) else "unknown tool"
