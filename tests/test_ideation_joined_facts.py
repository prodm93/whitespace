"""One fact found more than once: every source and name that any search read is kept."""

from __future__ import annotations

import json
import re

import pytest
from _ideation_council_helpers import PROFILE
from _ideation_evidence_helpers import fact, hits, need, plan_for, prepared, source
from _ideation_retrieval_fakes import ScriptedGraph, edge

from whitespace.agents._council_exploration import Explored
from whitespace.agents._council_reads import Facts
from whitespace.agents._evidence_text import record_lines
from whitespace.agents._evidence_view import render_pack
from whitespace.agents._graph_evidence import EvidenceSource
from whitespace.agents._ideation_evidence import PreparedIdeation
from whitespace.agents._role_evidence import ROLE_CHARS, RoleEvidence, render_role, trim
from whitespace.agents._role_ledger import RoleLedger
from whitespace.agents.council._idea_exploration import checked_draft, own_view
from whitespace.retrieval_errors import CouncilReadError
from whitespace.schemas.idea import CandidateIdea

_NEEDS = [need("Alpha sensor drift"), need("Beta patch delay")]


async def _text(graph: ScriptedGraph, needs: list[object] | None = None) -> str:
    retrieval = graph.retrieval()
    done = await retrieval.collect(needs or _NEEDS, PROFILE)  # type: ignore[arg-type]
    return retrieval.assemble(done, "").text


async def test_a_second_need_does_not_take_the_source_of_a_shared_fact_away() -> None:
    shared = edge("shared", "doc-shared")
    first = [*(edge(f"a{n}", f"doc-a{n}") for n in range(9)), shared]
    found = {"Alpha": first, "Beta": [shared]}

    both = await _text(ScriptedGraph(found))  # type: ignore[arg-type]
    alone = await _text(ScriptedGraph(found), _NEEDS[1:])  # type: ignore[arg-type, list-item]

    assert "text of doc-shared" in alone
    assert "text of doc-shared" in both


async def test_names_that_only_the_second_search_could_read_are_used() -> None:
    graph = ScriptedGraph({"Alpha": [edge("x", "doc")], "Beta": [edge("x", "doc")]})
    read_names = graph.read_names
    failures: list[Exception] = [CouncilReadError("The graph did not answer")]

    async def names(uuids: list[str], owner: str) -> dict[str, str]:
        if failures:
            raise failures.pop()
        return await read_names(uuids, owner)

    graph.read_names = names  # type: ignore[method-assign]

    text = await _text(graph)

    assert '"name x-from" -> "name x-to"' in text
    assert "name not available" not in text


def test_sources_of_two_searches_are_joined_in_order_and_the_rest_is_counted() -> None:
    first = hits(fact("x", "a", "b", more_sources=3), sources=(source("a"), source("b")))
    second = hits(fact("x", "b", "c", more_sources=3), sources=(source("b"), source("c")))

    pack = prepared(plan_for("A", "B"), first, second).pack

    (record,) = pack.records
    assert (record.record.source_ids, record.record.more_sources) == (("a", "b", "c"), 2)
    assert [s.source_id for s in pack.sources] == ["a", "b", "c"]


@pytest.mark.parametrize("late", [False, True])
def test_the_text_of_a_source_that_one_search_could_not_read_is_kept(late: bool) -> None:
    unread = hits(fact("x", "a"), sources=(source("a", "", status="unread"),))
    read = hits(fact("x", "a"), sources=(source("a", "decisive text"),))

    text = prepared(plan_for("A", "B"), *((unread, read) if late else (read, unread))).text

    assert "decisive text" in text


def _found_again(pack: PreparedIdeation) -> RoleEvidence:
    """What a member saw that found the first need's fact again, with a source of it."""
    ledger = RoleLedger("I1", {item.record.record_id: item.key for item in pack.pack.records})
    facts = Facts(records=(fact("x", "doc"),), sources=(source("doc", "decisive text"),))
    _, keys = ledger.add_facts(facts, 5_000)
    ledger.note("search_graph", "ok", "beta", "", keys)
    return ledger.evidence("finished")


@pytest.mark.parametrize(
    "known", [fact("x", more_sources=1), fact("x", "doc")], ids=["no source", "text not read"]
)
def test_a_source_that_a_member_read_for_a_given_fact_reaches_the_later_steps(
    known: object,
) -> None:
    unread = EvidenceSource(source_id="doc", name="doc", status="unread")
    ready = prepared(plan_for("A"), hits(known, sources=(unread,)))  # type: ignore[arg-type]
    seen = Explored(_found_again(ready), "")
    idea = CandidateIdea(title="Pipe", description="Uses [S.1].", source_model="m")

    view = own_view(ready, seen)
    (kept,), records = checked_draft([idea], view, ready, seen)
    saved = RoleEvidence.model_validate(json.loads(json.dumps(records)))
    later = render_pack(ready.pack, [saved], {"S.1"})

    assert "decisive text" not in ready.text
    assert kept.description == "Uses [S.1]."
    for text in (view, later):
        assert text.count("decisive text") == 1
        assert len(re.findall(r"^- \[S\.1\] ", text, re.M)) == 1


def test_a_given_fact_that_a_member_learned_nothing_about_is_not_saved_twice() -> None:
    ready = prepared(
        plan_for("A"), hits(fact("x", "doc"), sources=(source("doc", "decisive text"),))
    )
    seen = Explored(_found_again(ready), "")

    _, records = checked_draft([], own_view(ready, seen), ready, seen)

    assert records["records"] == () or records["records"] == []
    assert "decisive text" not in json.dumps(records)


def test_a_member_that_sees_one_fact_twice_keeps_both_sources() -> None:
    ledger = RoleLedger("G1")
    for name in ("first", "second"):
        read = Facts(records=(fact("x", name),), sources=(source(name, f"{name} text"),))
        ledger.add_facts(read, 5_000)

    text = render_role(ledger.evidence("finished"))

    assert '"first text"' in text and 'Source "second"' in text
    assert len(re.findall(r"^- \[G1\.1\] ", text, re.M)) == 1


def test_a_member_is_told_how_many_sources_are_not_listed() -> None:
    ledger = RoleLedger("G1")
    names = tuple("abcde")
    listed = Facts(records=(fact("x", *names),), sources=tuple(map(source, names)))
    unlisted = Facts(records=(fact("y", more_sources=2),), sources=())

    first, _ = ledger.add_facts(listed, 5_000)
    second, _ = ledger.add_facts(unlisted, 5_000)

    assert first.endswith('"c" and 2 more')
    assert second.endswith("sources not listed: 2")


@pytest.mark.parametrize("more", [0, 4])
def test_every_source_of_a_fact_is_listed_or_counted_at_any_length(more: int) -> None:
    record = fact("x", "a", "b", "c", more_sources=more)
    sources = {name: source(name, "text " * 20) for name in "abc"}
    whole = record_lines("S.1", record, sources, {}, 10_000)
    seen = set()

    for room in range(1, sum(map(len, whole)) + len(whole) + 1):
        lines = record_lines("S.1", record, sources, {}, room)
        assert sum(len(line) + 1 for line in lines) <= room
        if len(lines) > 1:
            left = re.search(r"Further sources not listed: (\d+)$", lines[-1])
            listed = sum("Source " in line for line in lines)
            assert listed + int(left.group(1) if left else 0) == 3 + more
            seen.add(listed)

    assert seen == {0, 1, 2, 3}


def test_facts_that_leave_no_room_for_their_sources_are_counted_in_the_status() -> None:
    plan = plan_for(*(f"need {n}" for n in range(120)))
    results = [
        hits(fact(f"f{n}", f"s{n}", content="c" * (20 + n % 90)), sources=(source(f"s{n}"),))
        for n in range(120)
    ]

    text = prepared(plan, *results).text

    blocks = re.findall(r"^- \[S\.\d+\] .*?(?=^- \[S|^Need |\Z)", text, re.S | re.M)
    bare = sum("Source" not in block and "Further sources" not in block for block in blocks)
    counted = re.search(r"Facts shown without their sources for length: (\d+)", text)
    assert 0 < bare == int(counted.group(1) if counted else 0)


@pytest.mark.parametrize("count", [3, 12, 40])
def test_the_saved_records_of_a_member_never_drop_a_source_silently(count: int) -> None:
    ledger = RoleLedger("G1")
    for n in range(count):
        names = tuple(f"d{n}-{i}" for i in range(3))
        read = Facts(
            records=(fact(f"f{n}", *names, content="c" * 120),),
            sources=tuple(source(name, "t" * 300) for name in names),
        )
        _, keys = ledger.add_facts(read, 5_000)
        ledger.note("search_graph", "ok", f"q{n}", "", keys)

    kept = trim(ledger.evidence("finished"), ())
    text = render_role(kept)

    blocks = re.findall(r"^- \[G1\.\d+\] .*?(?=^- |^Calls:|\Z)", text, re.S | re.M)
    assert len(text) <= ROLE_CHARS and 3 <= len(blocks) == len(kept.records)
    for block in blocks:
        left = re.search(r"Further sources not listed: (\d+)", block)
        assert block.count("Source ") + int(left.group(1) if left else 0) == 3
