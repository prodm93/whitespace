"""One member's evidence for the others: cited records first, a fixed length, stable keys."""

from __future__ import annotations

import pytest

from whitespace.agents._graph_evidence import EvidenceRecord, EvidenceSource, KeyedRecord
from whitespace.agents._role_evidence import (
    ROLE_CHARS,
    ActionNote,
    KeyedSource,
    RoleEvidence,
    render_role,
    trim,
)


def _record(number: int, length: int = 40) -> KeyedRecord:
    return KeyedRecord(
        key=f"G1.{number}",
        record=EvidenceRecord(
            record_id=f"fact-{number}",
            relation="LIMITS",
            origin_id="a",
            target_id="b",
            origin_name="Thermal Interface",
            target_name="Battery Pack",
            content=f"fact {number} " + "x" * length,
            source_ids=(f"doc-{number}",),
        ),
    )


def _source(number: int, key: str = "", length: int = 400) -> KeyedSource:
    text = f"text of document {number} " + "y" * length
    source = EvidenceSource(
        source_id=f"doc-{number}", name=f"Document {number}", excerpt=text, status="read"
    )
    return KeyedSource(key=key, source=source)


def _evidence(count: int, length: int = 40) -> RoleEvidence:
    numbers = range(1, count + 1)
    keys = tuple(f"G1.{n}" for n in numbers)
    return RoleEvidence(
        code="G1",
        records=tuple(_record(n, length) for n in numbers),
        sources=tuple(_source(n) for n in numbers),
        actions=(ActionNote(tool="search_graph", status="ok", asked="heat", keys=keys),),
    )


def test_the_last_cited_fact_survives_a_full_record() -> None:
    evidence = _evidence(60, length=400)

    kept = trim(evidence, {"G1.60", "G1.41"})
    text = render_role(kept)

    assert kept.cited == ("G1.41", "G1.60")
    assert text.index("[G1.41]") < text.index("[G1.60]") < text.index("[G1.1]")
    assert '"text of document 41' in text
    assert len(text) <= ROLE_CHARS


@pytest.mark.parametrize("count", [0, 1, 7, 60])
@pytest.mark.parametrize("length", [40, 480])
def test_every_kept_record_is_shown_within_the_limit(count: int, length: int) -> None:
    evidence = _evidence(count, length)

    kept = trim(evidence, {item.key for item in evidence.records})
    text = render_role(kept)

    assert len(text) <= ROLE_CHARS
    assert all(f"[{item.key}]" in text for item in kept.records)
    assert kept.keys == evidence.keys
    assert all(f"[{key}]" in text for key in kept.omitted[:20])


def test_what_was_saved_reads_the_same_after_it_is_loaded() -> None:
    kept = trim(_evidence(60, length=300), {"G1.5"})

    loaded = RoleEvidence.model_validate_json(kept.model_dump_json())

    assert loaded == kept
    assert render_role(loaded) == render_role(kept)
    assert render_role(trim(loaded, set(loaded.cited))) == render_role(kept)


def test_uncited_records_come_from_each_call_in_turn() -> None:
    evidence = _evidence(40, length=400).model_copy(
        update={
            "actions": (
                ActionNote(
                    tool="search_graph", status="ok", keys=tuple(f"G1.{n}" for n in range(1, 31))
                ),
                ActionNote(tool="inspect_entity", status="ok", keys=("G1.35", "G1.36")),
            )
        }
    )

    kept = {item.key for item in trim(evidence, ()).records}

    assert {"G1.1", "G1.35", "G1.2", "G1.36"} <= kept


def test_a_source_that_was_read_is_cited_by_its_own_key() -> None:
    evidence = RoleEvidence(
        code="G1",
        sources=(_source(1, key="G1.1", length=3_000), _source(2)),
        actions=(ActionNote(tool="read_episode", status="ok", keys=("G1.1",)),),
    )

    kept = trim(evidence, {"G1.1"})
    text = render_role(kept)

    assert '- [G1.1] Source "Document 1": "text of document 1' in text
    assert "Document 2" not in text
    assert 2_000 < len(text) <= ROLE_CHARS


def test_the_ending_and_every_kind_of_outcome_are_named() -> None:
    evidence = RoleEvidence(
        code="G3",
        actions=(
            ActionNote(tool="search_graph", status="unavailable"),
            ActionNote(tool="search_graph", status="empty", asked='a "quoted"\n# query'),
            ActionNote(tool="list_entities", status="ok", asked="heat", found=" with 2 entities"),
            ActionNote(tool="list_entities", status="ok", asked="heat", found=" with 2 entities"),
        ),
        ended="deadline",
    )

    text = render_role(trim(evidence, ()))

    lines = text.splitlines()
    assert lines[0] == "### Graph records of council member G3"
    assert lines[2:5] == [
        '- list_entities "heat": answered with 2 entities',
        "- search_graph: not available, so nothing is known",
        '- search_graph "a \\"quoted\\" # query": no match, '
        "which does not show that nothing exists",
    ]
    assert lines[-1] == "Time ran out."


def test_many_calls_are_counted_when_their_lines_do_not_fit() -> None:
    notes = tuple(
        ActionNote(tool="search_episodes", status="empty", asked=f"{n} " + "word " * 40)
        for n in range(8)
    )

    text = render_role(RoleEvidence(code="G1", actions=notes))

    assert "more calls" in text
