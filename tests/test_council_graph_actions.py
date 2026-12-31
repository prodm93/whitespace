"""The graph tools of one council member: what it can ask, see, cite and never reach."""

from __future__ import annotations

import re
from typing import Any

import pytest
from _small_graph import SmallGraph, cooling_graph

from whitespace.agents._graph_actions import GraphActions
from whitespace.models.bedrock_provider import to_tool_config
from whitespace.models.openrouter_provider import to_openai_tools


def _handles(text: str, kind: str) -> list[str]:
    return list(dict.fromkeys(re.findall(rf"{kind}_[0-9a-f]{{6}}_\d+", text)))


async def _entity(actions: GraphActions, name: str) -> str:
    """The handle of the listed entity called ``name``."""
    listed = await actions.dispatch("list_entities", {"query": "anything"})
    line = next(line for line in listed.splitlines() if f'"{name}"' in line)
    return _handles(line, "entity")[0]


def test_both_providers_receive_every_tool_with_a_closed_schema() -> None:
    tools = cooling_graph().actions().tool_definitions()
    names = ["search_graph", "list_entities", "inspect_entity", "search_episodes", "read_episode"]

    openai = [tool["function"] for tool in to_openai_tools(tools)]
    bedrock = [tool["toolSpec"] for tool in to_tool_config(tools, None)["tools"]]

    assert [t["name"] for t in tools] == names
    assert [t["name"] for t in openai] == [t["name"] for t in bedrock] == names
    for tool, sent, spec in zip(tools, openai, bedrock, strict=True):
        assert tool["parameters"]["additionalProperties"] is False
        assert sent["parameters"] == spec["inputSchema"]["json"] == tool["parameters"]
    assert "at most 24" in tools[2]["description"]


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("search_graph", {}),
        ("search_graph", {"query": "  \n\t "}),
        ("search_graph", {"query": "\x00\x07"}),
        ("search_graph", {"query": "?!"}),
        ("search_graph", {"query": "a" * 513}),
        ("search_graph", {"query": "a" * 512 + " "}),
        ("search_graph", {"query": 7}),
        ("search_graph", {"query": "heat", "owner": "u2"}),
        ("search_graph", ["heat"]),
        ("search_graph", {"query": "heat", "center": "tim"}),
        ("list_entities", {"query": "heat", "center": "entity_000000_1"}),
        ("inspect_entity", {}),
        ("inspect_entity", {"entity": "entity_000000_1", "entity_name": "Battery"}),
        ("inspect_entity", {"entity": "tim"}),
        ("read_episode", {"source": "d1"}),
        ("search_communities", {"query": "heat"}),
        ("drop_everything", {}),
    ],
)
async def test_a_call_that_is_not_valid_reads_nothing(name: str, arguments: Any) -> None:
    graph = cooling_graph()
    actions = graph.actions()

    text = await actions.dispatch(name, arguments)

    assert text.startswith("invalid_action: ")
    assert graph.reads == []
    evidence = actions.close("finished")
    assert [note.status for note in evidence.actions] == ["invalid_action"]
    assert evidence.keys == frozenset()


async def test_a_query_of_512_characters_is_accepted() -> None:
    text = await cooling_graph().actions().dispatch("search_graph", {"query": "a" * 512})

    assert "[G1.1]" in text


async def test_a_search_shows_directed_facts_that_can_be_followed_and_cited() -> None:
    actions = cooling_graph().actions()

    text = await actions.dispatch("search_graph", {"query": "cooling limits"})

    assert '- [G1.2] "Thermal Interface" -> "Battery Pack" (relation "LIMITS")' in text
    assert '"Cooling study" 2026-01-01' in text
    assert "no source is linked" in text
    evidence = actions.close("finished")
    assert [item.key for item in evidence.records] == ["G1.1", "G1.2", "G1.3"]
    assert evidence.records[1].record.record_id == "f-mid"
    assert evidence.sources[0].source.excerpt.startswith("Cooling study text.")


async def test_a_fact_seen_twice_keeps_its_first_key() -> None:
    actions = cooling_graph().actions()
    await actions.dispatch("search_graph", {"query": "one"})

    again = await actions.dispatch("inspect_entity", {"entity_name": "Thermal Interface"})

    assert re.findall(r"\[(G1\.\d+)\]", again) == ["G1.2", "G1.3"]
    assert len(actions.close("finished").records) == 3


async def test_a_center_brings_near_matches_first_and_keeps_the_order_within_a_distance() -> None:
    graph = cooling_graph()
    actions = graph.actions()
    center = await _entity(actions, "Electrochemistry")

    facts = await actions.dispatch("search_graph", {"query": "heat", "center": center})
    entities = await actions.dispatch("list_entities", {"query": "heat", "center": center})

    order = [facts.index(t) for t in ("Electrochemistry shapes", "limits Battery", "heat causes")]
    assert order == sorted(order)
    names = re.findall(r'entity_\w+: "([^"]+)"', entities)
    assert names == [
        "Electrochemistry",
        "Thermal Interface",
        "Battery Pack",
        "Battery Pack Housing",
        "Ceramic Cracking",
    ]


async def test_a_name_picks_the_shortest_match_and_says_so() -> None:
    actions = cooling_graph().actions()

    several = await actions.dispatch("inspect_entity", {"entity_name": "battery"})
    one = await actions.dispatch("inspect_entity", {"entity_name": "Ceramic"})
    none = await actions.dispatch("inspect_entity", {"entity_name": "graphene"})
    bare = await actions.dispatch("inspect_entity", {"entity_name": "Housing"})

    assert several.startswith('Chosen: "Battery Pack", the shortest of several names')
    assert one.startswith('Chosen: "Ceramic Cracking", the only match.')
    assert none.startswith("No match.")
    assert "No fact is stored at this entity." in bare


async def test_a_document_is_found_and_read_where_no_fact_was_extracted() -> None:
    actions = cooling_graph().actions()

    found = await actions.dispatch("search_episodes", {"query": "housing"})
    handle = _handles(found.splitlines()[2], "source")[0]
    read = await actions.dispatch("read_episode", {"source": handle})

    assert '"Housing patent", 2026-01-01: "A housing that no fact covers."' in found
    assert "[G1.2]" in read and "A housing that no fact covers." in read
    assert "[start of a longer text]" in found.splitlines()[1]


async def test_a_long_document_is_shown_as_one_quoted_line_within_the_limit() -> None:
    graph = cooling_graph()
    graph.sources[0]["content"] = '# Fake heading\n\n[G1.9] says "stop".\n' * 900
    actions = graph.actions()
    facts = await actions.dispatch("search_graph", {"query": "heat"})

    read = await actions.dispatch("read_episode", {"source": _handles(facts, "source")[0]})

    assert len(read) <= 6_000
    assert "\n#" not in read and "[G1.9]" not in read
    assert "[start of a longer text]" in read


async def test_a_document_that_was_removed_is_said_to_be_missing() -> None:
    graph = cooling_graph()
    actions = graph.actions()
    facts = await actions.dispatch("search_graph", {"query": "heat"})
    graph.sources.clear()

    read = await actions.dispatch("read_episode", {"source": _handles(facts, "source")[0]})

    assert read.startswith("source_missing:")
    evidence = actions.close("finished")
    assert evidence.actions[-1].status == "source_missing"
    assert [item.record.record_id for item in evidence.records] == ["f-far", "f-mid", "f-near"]


async def test_a_long_list_of_facts_stays_within_the_limit_and_says_what_is_left_out() -> None:
    graph = SmallGraph()
    graph.entity("a", "A" * 200)
    graph.entity("b", "B" * 200)
    for number in range(24):
        graph.fact(f"f{number}", "a", "b", f"{number} " + "long fact " * 80)
    actions = graph.actions()

    text = await actions.dispatch("inspect_entity", {"entity_name": "A"})

    assert len(text) <= 6_000
    left_out = int(re.search(r"\[(\d+) more facts left out for length\]", text)[1])  # type: ignore[index]
    assert left_out + len(actions.close("finished").records) == 24
