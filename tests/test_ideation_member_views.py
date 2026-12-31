"""The needs' evidence together with what the members saw: one fixed length for all of it."""

from __future__ import annotations

import re

import pytest
from _ideation_evidence_helpers import fact, hits, plan_for, prepared, source

from whitespace.agents._council_exploration import Explored
from whitespace.agents._evidence_view import ENVELOPE_CHARS, render_pack
from whitespace.agents._graph_evidence import (
    EvidencePack,
    EvidenceRecord,
    EvidenceSource,
    KeyedRecord,
)
from whitespace.agents._ideation_evidence import PreparedIdeation
from whitespace.agents._role_evidence import ActionNote, KeyedSource, RoleEvidence
from whitespace.agents.council._idea_exploration import own_view


def _pack(needs: int, facts: int = 12, letter: str = "c", length: int = 480) -> EvidencePack:
    plan = plan_for(*(f"need {n}" for n in range(needs)))
    results = [
        hits(
            *(fact(f"{n}-{r}", f"s{n}-{r}", content=letter * length) for r in range(facts)),
            sources=tuple(source(f"s{n}-{r}", letter * 800) for r in range(facts)),
        )
        for n in range(needs)
    ]
    return prepared(plan, *results).pack


def _member(code: str, count: int, letter: str = "m", again: tuple[str, ...] = ()) -> RoleEvidence:
    numbers = range(1, count + 1)
    keys = tuple(f"{code}.{n}" for n in numbers)
    return RoleEvidence(
        code=code,
        records=tuple(
            KeyedRecord(
                key=key,
                record=EvidenceRecord(
                    record_id=f"{code}-{key}",
                    relation="LIMITS",
                    origin_id="a",
                    target_id="b",
                    origin_name="Origin",
                    target_name="Target",
                    content=f"{key} says " + letter * 300,
                    source_ids=(f"{code}-doc",),
                ),
            )
            for key in keys
        ),
        sources=(
            KeyedSource(
                source=EvidenceSource(
                    source_id=f"{code}-doc", name="Doc", excerpt=letter * 700, status="read"
                )
            ),
        ),
        actions=(ActionNote(tool="search_graph", status="ok", asked="heat", keys=keys + again),),
    )


def _shown(text: str) -> list[str]:
    return re.findall(r"^- \[([SI]\d?\.\d+)\]", text, re.M)


@pytest.mark.parametrize("letter", ["c", "ж", '"', "\\", "😀"])
@pytest.mark.parametrize("needs", [1, 10, 50, 400])
def test_all_of_it_stays_within_the_envelope(needs: int, letter: str) -> None:
    members = [_member(f"I{n}", 40, letter) for n in (1, 2, 3)]

    text = render_pack(_pack(needs, letter=letter), members)

    assert len(text) <= ENVELOPE_CHARS
    assert all(f"council member I{n}" in text for n in (1, 2, 3))
    assert len(_shown(text)) == len(set(_shown(text)))


def test_room_that_is_kept_for_closing_words_is_left_free() -> None:
    pack, members = _pack(10), [_member("I1", 40)]

    full, kept_free = render_pack(pack, members), render_pack(pack, members, reserve=1_600)

    assert len(full) > ENVELOPE_CHARS - 2_000
    assert len(kept_free) <= len(full) - 1_500


def test_long_closing_words_are_cut_and_take_the_place_of_records() -> None:
    pack, member = _pack(10), _member("I1", 40)
    prepared_pack = PreparedIdeation(pack, "\n\n## ALREADY\n\n- old", "")

    view = own_view(prepared_pack, Explored(member, "w" * 9_000))

    evidence, _, closing = view.partition("\n\nYour own summary")
    assert len(evidence) <= len(render_pack(pack, [member])) - 1_400
    assert closing.count("w" * 1_500) == 1 and "w" * 1_501 not in closing
    assert view.endswith("## ALREADY\n\n- old")


def test_every_need_keeps_its_first_fact_beside_full_members() -> None:
    members = [_member(f"I{n}", 40) for n in (1, 2, 3)]

    text = render_pack(_pack(20, length=300), members)

    assert all(re.search(rf"^Need {n}\n- \[S\.", text, re.M) for n in range(1, 21))


def test_a_cited_fact_of_a_late_rank_comes_before_facts_nobody_cited() -> None:
    pack = _pack(10)
    late = pack.coverage[9].keys[-1]

    without, cited = render_pack(pack), render_pack(pack, cited={late})

    assert late not in _shown(without)
    assert late in _shown(cited)


def test_a_fact_that_a_member_found_again_comes_before_the_rest() -> None:
    pack = _pack(10)
    late = pack.coverage[9].keys[-1]

    text = render_pack(pack, [_member("I1", 0, again=(late,))])

    assert late in _shown(text)


def test_cited_facts_that_do_not_fit_are_named_or_counted() -> None:
    pack = _pack(10)
    few = {key for need in pack.coverage for key in need.keys[-3:]}
    (first, *_), (need, *_) = pack.records, pack.coverage
    keys = tuple(f"S.{n}" for n in range(1, 601))
    long = pack.model_copy(
        update={
            "records": tuple(first.model_copy(update={"key": key}) for key in keys),
            "coverage": (need.model_copy(update={"keys": keys}),),
        }
    )

    named = render_pack(pack, cited=few)
    counted = render_pack(long, cited=keys)

    missing = few - set(_shown(named))
    line = next(x for x in named.splitlines() if "Cited but left out" in x)
    assert missing and set(re.findall(r"S\.\d+", line)) == missing
    assert re.search(r"Cited but left out for length: \d+ facts", counted)
    assert len(counted) <= ENVELOPE_CHARS


def test_a_fact_that_only_a_member_shows_is_not_called_left_out() -> None:
    pack = _pack(10)
    cited = {key for need in pack.coverage for key in need.keys[-3:]}
    member = _member("I1", 1)

    def left_out(text: str) -> tuple[set[str], int]:
        line = next(x for x in text.splitlines() if "Cited but left out" in x)
        hidden = re.search(r"Search results left out for length: (\d+)", text)
        return set(re.findall(r"S\.\d+", line)), int(hidden.group(1)) if hidden else 0

    before, hidden = left_out(render_pack(pack, [member], cited))
    late = min(before)
    found = next(item for item in pack.records if item.key == late)
    text = render_pack(pack, [member.model_copy(update={"records": (found,)})], cited)

    assert late in _shown(text)
    assert left_out(text) == (before - {late}, hidden - 1)


def test_a_member_gets_what_the_needs_leave() -> None:
    member = _member("I1", 20)

    alone, crowded = render_pack(_pack(1, 1), [member]), render_pack(_pack(50), [member])

    own = [len([key for key in _shown(text) if key.startswith("I1")]) for text in (alone, crowded)]
    assert own[0] == 20
    assert 0 < own[1] < 20


def test_a_cited_record_of_a_member_is_shown_first_and_whole_keys_only() -> None:
    text = render_pack(_pack(50), [_member("I1", 40)], {"I1.40", "I1.4"})

    own = [key for key in _shown(text) if key.startswith("I1")]
    assert own[:2] == ["I1.4", "I1.40"]


def test_a_fact_shown_under_a_need_is_not_quoted_again_by_a_member() -> None:
    pack = _pack(1, 2)
    again = tuple(item.key for item in pack.records)

    text = render_pack(pack, [_member("I1", 1, again=again)])

    assert _shown(text) == [*again, "I1.1"]
    assert "[S.1]" in text.partition("council member I1")[2]


def test_the_same_records_always_read_the_same() -> None:
    pack, members = _pack(30), [_member("I1", 9), _member("I2", 9)]

    texts = {render_pack(pack, members, cited) for cited in (["S.9", "I2.7"], ["I2.7", "S.9"])}

    assert len(texts) == 1
