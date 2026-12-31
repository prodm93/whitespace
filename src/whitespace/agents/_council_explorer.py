"""Prepares what the members of one council run share, and gives each its private tools."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass

from whitespace.agents._community_actions import CouncilCommunities
from whitespace.agents._community_claims import DescriptionPolicy
from whitespace.agents._community_context import PREPARE_SECONDS, prepare_communities
from whitespace.agents._community_descriptions import CommunityDescriptions
from whitespace.agents._community_records import Communities, NoCommunities, load_published
from whitespace.agents._community_store import CommunityStore, CouncilScope, MemoryStore
from whitespace.agents._council_exploration import ExplorationSession, exploration_guard
from whitespace.agents._graph_actions import GraphActions
from whitespace.config import Config
from whitespace.models.router import ModelRouter
from whitespace.retrieval_errors import CheckpointIntegrityError
from whitespace.tools.graph_tools import GraphTools


@dataclass(frozen=True, slots=True)
class CouncilExploration:
    """What the members of one council run explore with; ``work_left`` is the time of a stage."""

    explorer: CouncilExplorer
    scope: CouncilScope
    store: CommunityStore
    communities: Communities
    work_left: float | None = None

    def sessions(
        self, codes: Sequence[str], known: Mapping[str, str] | None = None
    ) -> AbstractAsyncContextManager[dict[str, ExplorationSession]]:
        """One session for each member code, on one time limit that starts now.

        ``known`` maps the IDs of facts that all members were given to their keys.
        """
        return self.explorer.sessions(
            codes,
            self.scope,
            self.store,
            self.communities,
            work_left=self.work_left,
            known=known,
        )


class CouncilExplorer:
    """Built once for each pipeline. It keeps nothing of a council run."""

    def __init__(
        self,
        config: Config,
        graph_tools: GraphTools,
        router: ModelRouter,
        policy: DescriptionPolicy,
    ) -> None:
        self._config = config
        self._tools = graph_tools
        self._router = router
        self._policy = policy

    def scope(self, council: str, job: str, call: str) -> CouncilScope:
        """The council run ``call`` of ``job``, in the graph of the configured owner."""
        return CouncilScope(
            owner=self._config.graphiti_namespace, job=job, council=council, call=call
        )

    async def prepare(
        self, scope: CouncilScope, store: CommunityStore, *, seconds: float = PREPARE_SECONDS
    ) -> Communities:
        """The groups of entities for all members of the run, or why there are none."""
        return await prepare_communities(self._tools, scope, store, seconds=seconds)

    async def in_memory(self, council: str, job: str, call: str) -> CouncilExploration:
        """An exploration whose groups are made now and kept in this process only."""
        scope, store = self.scope(council, job, call), MemoryStore()
        return CouncilExploration(self, scope, store, await self.prepare(scope, store))

    async def saved(
        self, scope: CouncilScope, store: CommunityStore, *, work_left: float
    ) -> CouncilExploration:
        """An exploration with the groups that an earlier step saved in ``store``."""
        groups = await load_published(store, scope)
        if groups is None:
            raise CheckpointIntegrityError("Saved data about the knowledge graph is missing.")
        return CouncilExploration(self, scope, store, groups, work_left)

    @asynccontextmanager
    async def sessions(
        self,
        codes: Sequence[str],
        scope: CouncilScope,
        store: CommunityStore,
        communities: Communities,
        *,
        work_left: float | None = None,
        known: Mapping[str, str] | None = None,
    ) -> AsyncIterator[dict[str, ExplorationSession]]:
        """One session for each member code, on one time limit that starts now.

        The explanations of groups are shared by all sessions and stop at the end.
        """
        guard = exploration_guard(work_left)
        descriptions = None
        if not isinstance(communities, NoCommunities):
            descriptions = CommunityDescriptions(
                self._router, communities, store, scope, self._policy
            )
        shared = CouncilCommunities(communities, descriptions)
        try:
            yield {
                code: ExplorationSession(
                    GraphActions(
                        self._config,
                        self._tools,
                        code=code,
                        guard=guard,
                        communities=shared,
                        known=known,
                    ),
                    guard,
                )
                for code in codes
            }
        finally:
            guard.cancel()
            if descriptions is not None:
                await descriptions.close()


def build_explorer(config: Config, graph_tools: GraphTools, router: ModelRouter) -> CouncilExplorer:
    """The explorer with the description limits of ``config``."""
    policy = DescriptionPolicy(
        limit=config.community_description_limit,
        per_role=config.community_description_limit_per_role,
    )
    return CouncilExplorer(config, graph_tools, router, policy)
