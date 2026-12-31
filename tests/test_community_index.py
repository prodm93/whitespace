"""The search for a group: by words, by meaning, and in an order that does not drift."""

from __future__ import annotations

from collections.abc import Sequence

from _community_fakes import projected_link

from whitespace.tools.graph._communities import CommunityIndex
from whitespace.tools.graph._projection import ProjectedEntity, Projection


def _index(
    names: dict[str, str],
    links: Sequence[tuple[str, str, str]],
    groups: Sequence[Sequence[str]],
    relation: str = "RELATES",
) -> CommunityIndex:
    projection = Projection(
        owner="u1",
        as_of="2026-01-01",
        entities=tuple(ProjectedEntity(uuid=u, name=n) for u, n in names.items()),
        links=tuple(
            projected_link(f"f{number}", a, b, fact, relation)
            for number, (a, b, fact) in enumerate(links)
        ),
    )
    return CommunityIndex(projection, groups, projection.fingerprint())


def _cooling(
    groups: Sequence[Sequence[str]] = (("tim", "pack"), ("mould", "resin")),
) -> CommunityIndex:
    return _index(
        {
            "tim": "Thermal Interface",
            "pack": "Battery Pack",
            "mould": "Injection Mould",
            "resin": "Epoxy Resin",
        },
        [
            ("tim", "pack", "The interface limits how fast the pack sheds heat."),
            ("mould", "resin", "The mould shapes the resin."),
            ("tim", "resin", "The interface is filled with resin."),
        ],
        groups,
    )


def _labels(index: CommunityIndex, query: str, hits: Sequence[str] = ()) -> list[str]:
    return [match.community.label for match in index.search(query, hits, limit=5)]


def test_a_group_is_found_by_the_words_of_its_members_and_facts() -> None:
    index = _cooling()

    assert _labels(index, "battery")[0] == "Thermal Interface, Battery Pack"
    assert _labels(index, "SHEDS?") == ["Thermal Interface, Battery Pack"]
    assert _labels(index, "RELATES") != []
    assert _labels(index, "graphene") == []


def test_a_group_is_found_by_meaning_where_no_word_matches() -> None:
    index = _cooling()

    assert _labels(index, "cooling of cells", ["pack"]) == ["Thermal Interface, Battery Pack"]
    assert _labels(index, "cooling of cells", ["gone"]) == []


def test_the_best_hit_of_a_group_counts_and_both_orders_are_joined() -> None:
    index = _cooling()

    by_hits = _labels(index, "cooling", ["resin", "tim", "pack", "mould"])
    joined = _labels(index, "battery", ["resin", "pack"])

    assert by_hits[0] == "Epoxy Resin, Injection Mould"
    assert joined[0] == "Thermal Interface, Battery Pack"


def test_the_order_does_not_depend_on_the_order_of_the_groups() -> None:
    first = _cooling((("tim", "pack"), ("mould", "resin")))
    second = _cooling((("resin", "mould"), ("pack", "tim")))

    for query in ("resin", "the", "interface"):
        ids = [
            [match.community.id for match in index.search(query, ["pack", "mould"], limit=5)]
            for index in (first, second)
        ]
        assert ids[0] == ids[1]


def test_a_small_group_is_found_among_many_large_ones() -> None:
    names = {"small-a": "Solid Electrolyte", "small-b": "Dendrite"}
    links = [("small-a", "small-b", "Dendrite growth cracks the electrolyte.")]
    groups = [["small-a", "small-b"]]
    for number in range(49):
        members = [f"g{number}-{n}" for n in range(12)]
        names |= {uuid: f"Topic {number} part {n}" for n, uuid in enumerate(members)}
        names[members[0]] = f"Electrolyte supplier {number}"
        links += [(members[0], uuid, "The growth of the market is steady.") for uuid in members[1:]]
        groups.append(members)

    index = _index(names, links, groups)

    assert len(index) == 50
    assert _labels(index, "dendrite growth in an electrolyte")[0] == "Dendrite, Solid Electrolyte"


def test_a_link_between_two_groups_is_searched_in_both_and_shown_last() -> None:
    index = _cooling()

    matches = index.search("filled", [], limit=5)

    assert len(matches) == 2
    assert all(match.links[0].fact == "The interface is filled with resin." for match in matches)
    community = index.search("battery", [], limit=1)[0].community
    assert [link.uuid for link in community.links] == ["f0", "f2"]


def test_the_members_that_were_found_come_first() -> None:
    index = _index(
        {f"m{n}": f"Member {n}" for n in range(6)},
        [("m0", f"m{n}", f"fact {n}") for n in range(1, 6)],
        [[f"m{n}" for n in range(6)]],
    )

    (match,) = index.search("anything", ["m4", "m2"], limit=5)

    assert [entity.uuid for entity in match.members[:3]] == ["m4", "m2", "m0"]
    assert match.community.label == "Member 0, Member 1, Member 2"


def test_an_entity_without_a_link_is_a_group_without_facts() -> None:
    index = _index({"a": "Lone Entity", "b": ""}, [], [["a"], ["b"]])

    (match,) = index.search("lone", [], limit=5)

    assert match.community.links == ()
    assert index.get(match.community.id) is match.community
    assert index.get("unknown") is None


def test_an_empty_graph_has_no_groups() -> None:
    index = _index({}, [], [])

    assert len(index) == 0
    assert index.search("anything", ["a"], limit=5) == []
