"""The group tools of one member: leads to follow, own handles, and an explanation on request."""

from __future__ import annotations

import asyncio
import re
from typing import Any

import pytest
from _community_fakes import SCOPE, Explainer, answer, handles
from _small_graph import SmallGraph, cooling_graph
from neo4j.exceptions import ServiceUnavailable

from whitespace.agents._community_actions import CouncilCommunities
from whitespace.agents._community_claims import DescriptionPolicy
from whitespace.agents._community_context import prepare_communities
from whitespace.agents._community_descriptions import CommunityDescriptions
from whitespace.agents._community_records import Communities, NoCommunities
from whitespace.agents._community_store import MemoryStore
from whitespace.agents._graph_actions import GraphActions
from whitespace.agents._tool_loop import TerminalToolError
from whitespace.config import Config
from whitespace.models.bedrock_provider import to_tool_config
from whitespace.models.openrouter_provider import to_openai_tools
from whitespace.retrieval_errors import RetrievalOwnershipError
from whitespace.tools.graph._communities import CommunityIndex
from whitespace.tools.graph._group_process import Groups


def two_topics() -> SmallGraph:
    """The cooling graph and a second topic with no word in common with it."""
    graph = cooling_graph()
    graph.entity("mould", "Injection Mould")
    graph.entity("resin", "Epoxy Resin")
    graph.fact("f-resin", "mould", "resin", "Injection Mould shapes Epoxy Resin.", episodes=["d2"])
    return graph


class Run:
    """One council run over ``graph`` with groups given by hand and one shared service."""

    def __init__(self, graph: SmallGraph, model: Explainer | None = None) -> None:
        self.graph = graph
        self.model = model or Explainer()

    async def start(self) -> Run:
        async def by_topic(given: Any, _seconds: float) -> Groups:
            second = tuple(sorted({"mould", "resin"} & set(given)))
            return tuple(g for g in (tuple(sorted(set(given) - set(second))), second) if g)

        groups = await prepare_communities(self.graph.tools(), SCOPE, MemoryStore(), group=by_topic)
        assert isinstance(groups, CommunityIndex)
        self.service = CommunityDescriptions(
            self.model,  # type: ignore[arg-type]
            groups,
            MemoryStore(),
            SCOPE,
            DescriptionPolicy(),
        )
        self.shared = CouncilCommunities(groups, self.service)
        return self

    def member(self, code: str = "G1") -> GraphActions:
        return _member(self.graph, self.shared, code)


def _member(graph: SmallGraph, shared: CouncilCommunities, code: str = "G1") -> GraphActions:
    config = Config(_env_file=None, graphiti_namespace="u1")  # type: ignore[call-arg]
    return GraphActions(config, graph.tools(), code=code, communities=shared)


async def _clusters(actions: GraphActions, query: str = "resin") -> list[str]:
    return handles(await actions.dispatch("search_communities", {"query": query}), "community")


async def test_all_seven_tools_reach_both_providers() -> None:
    tools = (await Run(two_topics()).start()).member().tool_definitions()

    names = [tool["name"] for tool in tools]
    assert names[-2:] == ["search_communities", "describe_community"] and len(names) == 7
    assert [t["function"]["name"] for t in to_openai_tools(tools)] == names
    assert [t["toolSpec"]["name"] for t in to_tool_config(tools, None)["tools"]] == names


async def test_a_search_gives_leads_that_the_other_tools_follow() -> None:
    run = await Run(two_topics()).start()
    actions = run.member()

    text = await actions.dispatch("search_communities", {"query": "epoxy"})
    resin = next(h for h in handles(text, "entity") if f'{h} "Epoxy Resin"' in text)
    entity = await actions.dispatch("inspect_entity", {"entity": resin})
    source = await actions.dispatch("read_episode", {"source": handles(text, "source")[0]})

    assert '"Epoxy Resin, Injection Mould", 2 members, 1 facts' in text
    assert "Injection Mould shapes Epoxy Resin." in entity
    assert "A housing that no fact covers." in source
    assert run.model.requests == [] and run.service.counts == {"embedding_inputs": 1}


async def test_searching_and_reading_alone_asks_for_no_explanation() -> None:
    run = await Run(two_topics()).start()
    actions = run.member()
    for query in ("heat", "resin", "nothing here"):
        await _clusters(actions, query)
    await actions.dispatch("search_graph", {"query": "heat"})
    await run.service.close()

    assert run.model.requests == []


async def test_an_explanation_names_its_facts_and_changes_no_search() -> None:
    run = await Run(two_topics()).start()
    actions, other = run.member(), run.member("G2")
    before = await other.dispatch("search_communities", {"query": "resin"})

    text = await actions.dispatch(
        "describe_community", {"community": (await _clusters(actions, "epoxy"))[0]}
    )
    after = await other.dispatch("search_communities", {"query": "resin"})

    assert '"A cluster": "One limits the other."' in text
    assert "This is a lead, not evidence." in text
    assert re.search(r'\[G1\.\d+\] "Injection Mould" -> "Epoxy Resin"', text)
    assert before == after


async def test_three_members_share_one_explanation_under_their_own_handles() -> None:
    run = await Run(two_topics()).start()
    members = [run.member(code) for code in ("G1", "G2", "G3")]
    found = [(await _clusters(member, "epoxy"))[0] for member in members]

    texts = await asyncio.gather(
        *(
            member.dispatch("describe_community", {"community": handle})
            for member, handle in zip(members, found, strict=True)
        )
    )

    assert len(run.model.requests) == 1
    assert len(set(found)) == 3
    for text, member in zip(texts, members, strict=True):
        own = {h.split("_")[1] for h in handles(text, "entity") + handles(text, "source")}
        assert len(own) == 1
        others = [m for m in members if m is not member]
        for other in others:
            refused = await other.dispatch("inspect_entity", {"entity": handles(text, "entity")[0]})
            assert refused.startswith("invalid_action: ")


async def test_a_handle_that_was_not_given_reserves_nothing() -> None:
    run = await Run(two_topics()).start()
    first, second = run.member("G1"), run.member("G2")
    theirs = (await _clusters(first))[0]
    entity = handles(await first.dispatch("list_entities", {"query": "heat"}), "entity")[0]
    index = run.shared.groups
    assert isinstance(index, CommunityIndex)
    raw = index.search("resin", [], limit=1)[0].community.id

    for actions, handle in ((second, theirs), (first, entity), (first, raw)):
        text = await actions.dispatch("describe_community", {"community": handle})
        assert text.startswith("invalid_action: ")

    assert run.service.counts == {"embedding_inputs": 1} and run.model.requests == []


async def test_a_failed_explanation_still_gives_the_plain_leads() -> None:
    run = await Run(two_topics(), Explainer(lambda _text: "no json")).start()
    actions = run.member()

    text = await actions.dispatch(
        "describe_community", {"community": (await _clusters(actions, "epoxy"))[0]}
    )

    assert "has no explanation: the answer was not usable" in text
    assert '"Epoxy Resin"' in text and "Injection Mould shapes Epoxy Resin." in text
    assert (await _clusters(actions, "epoxy"))[0] in handles(
        await actions.dispatch("search_communities", {"query": "epoxy"}), "community"
    )


async def test_words_alone_are_used_where_the_search_by_meaning_fails() -> None:
    run = await Run(two_topics()).start()
    run.graph.error = ServiceUnavailable("search is down")

    text = await run.member().dispatch("search_communities", {"query": "epoxy"})

    assert text.startswith("Word matches only")
    assert '"Epoxy Resin, Injection Mould"' in text


async def test_a_search_by_meaning_finds_a_group_without_a_common_word() -> None:
    run = await Run(two_topics()).start()
    run.graph.entities.sort(key=lambda entity: entity["uuid"] != "resin")

    text = await run.member().dispatch("search_communities", {"query": "polymers"})

    assert text.index('"Epoxy Resin, Injection Mould"') < text.index("Battery Pack")


async def test_a_run_without_groups_says_so_and_goes_on() -> None:
    graph = two_topics()
    groups: Communities = NoCommunities("projection_limit")
    actions = _member(graph, CouncilCommunities(groups))

    text = await actions.dispatch("search_communities", {"query": "epoxy"})

    assert text.startswith("unavailable: ") and "projection_limit" in text
    assert "[G1.1]" in await actions.dispatch("search_graph", {"query": "heat"})
    assert [n.status for n in actions.close("finished").actions] == ["unavailable", "ok"]


async def test_a_foreign_entity_in_the_search_by_meaning_ends_the_run() -> None:
    run = await Run(two_topics()).start()
    run.graph.leaks = True

    with pytest.raises(TerminalToolError) as caught:
        await run.member().dispatch("search_communities", {"query": "epoxy"})
    assert isinstance(caught.value.__cause__, RetrievalOwnershipError)


async def test_long_names_and_facts_stay_within_the_limit() -> None:
    graph = SmallGraph()
    for n in range(12):
        graph.entity(f"a{n}", f"Cooling {n} " + "A" * 300)
        graph.entity(f"b{n}", f"Heating {n} " + "B" * 300)
        graph.fact(f"f{n}", f"a{n}", f"b{n}", "cooling " * 200)
    groups = await prepare_communities(graph.tools(), SCOPE, MemoryStore())
    actions = _member(graph, CouncilCommunities(groups))

    text = await actions.dispatch("search_communities", {"query": "cooling"})

    assert len(handles(text, "community")) == 5
    assert len(text) <= 6_000


async def test_a_group_without_facts_is_shown_with_its_members() -> None:
    graph = SmallGraph()
    graph.entity("lone", "Lone Entity")
    groups = await prepare_communities(graph.tools(), SCOPE, MemoryStore())
    model = Explainer(lambda _text: answer())
    assert isinstance(groups, CommunityIndex)
    service = CommunityDescriptions(
        model,  # type: ignore[arg-type]
        groups,
        MemoryStore(),
        SCOPE,
        DescriptionPolicy(),
    )
    actions = _member(graph, CouncilCommunities(groups, service))

    text = await actions.dispatch(
        "describe_community", {"community": (await _clusters(actions, "lone"))[0]}
    )

    assert "no fact is stored for this cluster" in text and '"Lone Entity"' in text
    assert model.requests == []
