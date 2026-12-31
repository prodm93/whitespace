"""What reaches the ideas when the useful evidence is a small part of a large graph."""

from __future__ import annotations

import re
from typing import Any

from _gap_traversal_helpers import say, use
from _ideation_council_helpers import ROLES, IdeationModels, cite_own, ideation, verdict
from _ideation_evidence_helpers import need
from _small_graph import SmallGraph

_NEEDS = [
    need("Perovskite moisture ingress", why_unmet="Encapsulant seals delaminate"),
    need("Catheter biofilm", why_unmet="Antimicrobial coatings leach away"),
    need("Turbine icing", why_unmet="Heaters drain the generator"),
]
_ONE_QUERY = "Retrieve patent landscape context for ideation on unmet needs"
_TARGETS = ("Encapsulant loses Edge Bond.", "Leaching empties Catheter Coating.")


class WordGraph(SmallGraph):
    """A search returns the rows that share words with its text, the closest first."""

    def searched(self, cypher: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        if "query" not in params:
            return []
        wanted = _words(str(params["query"]).partition(" AND ")[2])
        scored = [
            (len(wanted & _words(" ".join(str(row.get(k, "")) for k in _TEXTS))), row)
            for row in super().searched(cypher, params)
        ]
        return [row for score, row in sorted(scored, key=lambda s: -s[0]) if score]


_TEXTS = ("fact", "name", "summary", "content")


def _words(text: str) -> set[str]:
    return {word[:6] for word in re.findall(r"[a-z]{4,}", text.lower())}


def _large_graph() -> WordGraph:
    """Forty groups of eight about patents, two small groups that matter, and one bare source."""
    graph = WordGraph()
    for group in range(40):
        for n in range(8):
            graph.entity(f"p{group:02}-{n}", f"Patent Landscape {group}-{n}")
            if n:
                text = f"Patent landscape {group} context unmet needs item {n}."
                graph.fact(f"n{group:02}-{n}", f"p{group:02}-0", f"p{group:02}-{n}", text)
    graph.source("seal-doc", "Edge seal trial", "Seals failed after 400 hours of damp heat.")
    graph.entity("seal", "Encapsulant")
    graph.entity("edge", "Edge Bond")
    graph.fact("seal-edge", "seal", "edge", _TARGETS[0], episodes=["seal-doc"])
    graph.entity("leach", "Leaching")
    graph.entity("coat", "Catheter Coating")
    graph.fact("leach-coat", "leach", "coat", _TARGETS[1])
    graph.source("ice-doc", "Icing field notes", "Turbine blades shed ice when flexed at dawn.")
    return graph


def _follow(_role: str, number: int, last: str) -> Any:
    """Look for a small group, then for a source that no fact covers, and read it."""
    if number == 1:
        return use(
            ("search_communities", {"query": "Encapsulant"}),
            ("search_episodes", {"query": "turbine icing"}),
        )
    if number == 2:
        return use(("read_episode", {"source": re.findall(r"source_\w+", last)[-1]}))
    return say("Done.")


async def test_every_need_gets_its_own_evidence_and_one_query_for_all_gets_none() -> None:
    run = ideation(graph=_large_graph())

    pack = (await run.prepare(_NEEDS)).pack
    found = await run.graph.tools().edges.search_edges(_ONE_QUERY, "u1", limit=12)

    facts = {item.key: item.record.content for item in pack.records}
    assert [need.status for need in pack.coverage] == ["hits", "hits", "empty"]
    assert [facts[need.keys[0]] for need in pack.coverage[:2]] == list(_TARGETS)
    assert found and not set(_TARGETS) & {edge.properties["fact"] for edge in found}


async def test_a_small_group_is_found_among_many_larger_ones() -> None:
    run = ideation(IdeationModels(turn=_follow), _large_graph())

    await run.first(_NEEDS)

    first = run.models.of("explore", ROLES[0])[1][-2]["content"]
    clusters = re.findall(r'^- community_\w+: "([^"]*)"', first, re.M)
    assert clusters[0] == "Edge Bond, Encapsulant"


async def test_a_source_without_a_fact_reaches_the_proposal() -> None:
    models = IdeationModels(turn=_follow, draft=cite_own, sources=[f"{ROLES[1]}-1"])
    models.judge = lambda _round: [verdict(f"{role}-1") for role in ROLES]
    models.provenance = ["[I2.1] Icing field notes"]
    run = ideation(models, _large_graph())

    state = await run.first(_NEEDS)
    (proposal,), _ = await run.finish(state)

    assert state["evidence_by_role"][ROLES[1]]["cited"] == ["I2.1"]
    assert "Turbine blades shed ice" in models.asked("IdeationProposals")
    assert proposal.provenance == ["[I2.1] Icing field notes"]
