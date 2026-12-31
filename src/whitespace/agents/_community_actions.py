"""The two tools for groups of entities: find some, and ask what connects one."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from whitespace.agents._community_claims import OutcomeStatus
from whitespace.agents._community_descriptions import CommunityDescriptions
from whitespace.agents._community_records import Communities, NoCommunities
from whitespace.agents._council_reads import CouncilReads, Facts
from whitespace.agents._evidence_text import quoted
from whitespace.agents._graph_results import DATA_NOTICE, Show
from whitespace.agents._role_ledger import RESULT_CHARS, RoleLedger
from whitespace.domain import Edge
from whitespace.models.dispatch_guard import DispatchGuard
from whitespace.retrieval_errors import CheckpointIntegrityError, CouncilReadError
from whitespace.timebox import TimeBoxExceeded, within
from whitespace.tools.graph._communities import CommunityIndex, Match
from whitespace.tools.graph._projection import ProjectedEntity, ProjectedLink

GROUPS = 5
_HITS = 50
_HIT_SECONDS = 8.0
_MEMBERS = 5
_LEADS = 2
_SUPPORT = 5
_MEMBER_CHARS = 60

_WORDS_ONLY = "Word matches only: the search by meaning was not available."
_NO_EXPLANATION: dict[OutcomeStatus, str] = {
    "no_evidence": "no fact is stored for this cluster",
    "budget_exhausted": "the council has used up its explanations; this will not change",
    "deadline": "it did not arrive in time",
    "invalid_response": "the answer was not usable",
    "generation_failed": "the model gave no answer",
}


@dataclass(frozen=True, slots=True)
class CouncilCommunities:
    """What all members of a council run share: its groups, and their explanations."""

    groups: Communities
    descriptions: CommunityDescriptions | None = None


class CommunityActions:
    """The group tools of one council member; ``ledger`` holds that member's own handles."""

    def __init__(self, shared: CouncilCommunities, reads: CouncilReads, ledger: RoleLedger) -> None:
        self._shared = shared
        self._reads = reads
        self._ledger = ledger

    async def search(self, name: str, query: str) -> Show:
        index = self._shared.groups
        if isinstance(index, NoCommunities):
            return self._without(name, index)
        note = ""
        if self._shared.descriptions is not None:
            self._shared.descriptions.counts["embedding_inputs"] += 1
        try:
            hits = await within(self._reads.nearest(query, _HITS), _HIT_SECONDS, grace=0.5)
        except (CouncilReadError, TimeBoxExceeded, TimeoutError):
            hits, note = [], f"{_WORDS_ONLY}\n"
        found = await self._reads.checked(
            lambda: asyncio.to_thread(index.search, query, hits, limit=GROUPS)
        )
        leads = await self._reads.checked(
            lambda: asyncio.gather(*(self._facts(index, match.links[:_LEADS]) for match in found))
        )

        def show() -> str:
            if not found:
                self._ledger.note(name, "empty", query)
                return f"{note}No cluster matches. That does not show that nothing exists."
            head = f"{note}{DATA_NOTICE}"
            room = (RESULT_CHARS - len(head)) // len(found)
            parts, keys = [head], []
            for match, facts in zip(found, leads, strict=True):
                text, shown = self._cluster(match, facts, room)
                parts.append(text)
                keys += shown
            self._ledger.note(name, "ok", query, f" with {len(found)} clusters", keys)
            return "\n".join(parts)

        return show

    async def describe(self, name: str, handle: str, guard: DispatchGuard) -> Show:
        index, descriptions = self._shared.groups, self._shared.descriptions
        community_id = self._ledger.resolve("community", handle)
        if isinstance(index, NoCommunities) or descriptions is None:
            raise CheckpointIntegrityError(
                "A group of the knowledge graph that was found before is now missing."
            )
        community = index.get(community_id)
        if community is None:
            raise CheckpointIntegrityError(
                "A group of the knowledge graph that was found before is now missing."
            )
        outcome = await self._reads.checked(
            lambda: descriptions.describe(self._ledger.code, community, guard)
        )
        links = {link.uuid: link for link in community.links}
        if not links.keys() >= set(outcome.facts):
            raise CheckpointIntegrityError(
                "A saved group description names facts that its group does not have."
            )
        support = [links[uuid] for uuid in outcome.facts] or community.links
        facts = await self._facts(index, support[:_SUPPORT])

        def show() -> str:
            label = quoted(community.label or "unnamed", limit=300)
            if outcome.status == "described":
                head = (
                    f"{DATA_NOTICE}\nCluster {label}, explained by a model as "
                    f"{quoted(outcome.name)}: "
                    f"{quoted(outcome.summary)}\nThis is a lead, not evidence. Check it against "
                    "the facts it names and their sources:\n"
                )
            else:
                reason = _NO_EXPLANATION[outcome.status]
                head = (
                    f"{DATA_NOTICE}\nCluster {label} has no explanation: {reason}. What it holds:\n"
                )
                head += f"{self._members(community.members)}\n"
            text, keys = self._ledger.add_facts(facts, RESULT_CHARS - len(head))
            self._ledger.note(name, "ok", community.label, f" ({outcome.status})", keys)
            return head + text

        return show

    def _without(self, name: str, none: NoCommunities) -> Show:
        def show() -> str:
            self._ledger.note(name, "unavailable")
            return (
                f"unavailable: this run has no clusters ({none.reason}) and that will not change. "
                "Use the other tools."
            )

        return show

    def _cluster(self, match: Match, facts: Facts, room: int) -> tuple[str, list[str]]:
        community = match.community
        handle = self._ledger.handle("community", community.id)
        label = quoted(community.label or "unnamed", limit=300)
        head = (
            f"- {handle}: {label}, {len(community.members)} "
            f"members, {len(community.links)} facts\n{self._members(match.members)}"
        )
        text, keys = self._ledger.add_facts(facts, room - len(head) - 2)
        return f"{head}\n{text}" if text else head, keys

    def _members(self, members: Sequence[ProjectedEntity]) -> str:
        shown = [
            f"{self._ledger.handle('entity', member.uuid)} "
            f"{quoted(member.name[:_MEMBER_CHARS], limit=110)}"
            for member in members[:_MEMBERS]
        ]
        return f"  members: {', '.join(shown)}"

    async def _facts(self, index: CommunityIndex, links: Iterable[ProjectedLink]) -> Facts:
        edges = [_edge(link) for link in links]
        names = {end: index.name(end) for edge in edges for end in (edge.source_id, edge.target_id)}
        return await self._reads.with_sources(edges, names)


def _edge(link: ProjectedLink) -> Edge:
    values = {
        "fact": link.fact,
        "episodes": list(link.episodes),
        "valid_at": link.valid_at,
        "invalid_at": link.invalid_at,
        "created_at": link.created_at,
    }
    return Edge(
        id=link.uuid,
        edge_type=link.relation or "RELATES_TO",
        source_id=link.source,
        target_id=link.target,
        properties=values,
    )
