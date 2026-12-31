"""What counts as a citation key, and what is left of a text or a source when a key goes."""

from __future__ import annotations

import pytest

from whitespace.agents._citations import (
    UNSUPPORTED,
    cited_keys,
    entry_keys,
    known_ideation_sources,
    mark_unsupported,
    shown_keys,
    with_known_keys,
    without_invented,
    without_keys,
    without_record_keys,
)
from whitespace.agents._evidence_text import quoted
from whitespace.schemas.gap import CandidateGap


@pytest.mark.parametrize(
    "text",
    [
        "An I4.0 gateway for Industry 4.0 (I4.0) plants.",
        "A PCIe G5.0 link and a G5.0 card.",
        "Release S.0 of the F16 jet [the F16 jet].",
        "Table S.3, section I2.3.1 and clause G1.2.3",
        "Balanced to ISO 21940 G2.5, not G6.3 (G2.5).",
        "Balance grades [ISO 21940 G2.5] and [Table S.3] apply [the F16 jet].",
        "By law [Patents Act S.5], [Annex S.3] and [Figs. S.3].",
        "As shown [Smith 2021\u2013Table S.3, an I4.0 kit].",
    ],
)
def test_ordinary_text_that_looks_like_a_key_stays(text: str) -> None:
    assert cited_keys(text) == set()
    assert without_keys(text) == text


@pytest.mark.parametrize(
    ("text", "keys"),
    [
        ("[S.1, I2.13] and [I3.4]", {"S.1", "I2.13", "I3.4"}),
        ("[S.1 and S.9], [G1.2 or F3]", {"S.1", "S.9", "G1.2", "F3"}),
        ("[see S.9] [source: G1.2] [F1 F2] [S.4: Seal]", {"S.9", "G1.2", "F1", "F2", "S.4"}),
        ("[S.1-S.4] [F7\u2013F9]", {"S.1", "S.4", "F7", "F9"}),
        ("[F7/F9] [F1 S.2]", {"F7", "F9", "F1", "S.2"}),
        ("[F3 G1.4] [F5-I1.6]", {"F3", "G1.4", "F5", "I1.6"}),
        ("[finding F1] and [findings F2, F3]", {"F1", "F2", "F3"}),
        ("[Finding (F1)] and [Findings (F2, F3)]", {"F1", "F2", "F3"}),
        ("[Kiln study (S.1, F7)] [F8 (S.2)]", {"S.1", "F7", "F8", "S.2"}),
        ("[based on S.99] [ref G9.9] [evidence: S.8]", {"S.99", "G9.9", "S.8"}),
        ("[Kiln study S.99]", {"S.99"}),
    ],
)
def test_every_key_between_square_brackets_counts(text: str, keys: set[str]) -> None:
    assert cited_keys(text) == keys


def test_an_entry_of_a_list_can_start_with_keys_without_brackets() -> None:
    entries = ["G1.3", "S.4: Seal", "S.6 and S.4 Seal", "F7, S.5 Seal", "S.8 Seal", "S.9, Seal"]

    assert entry_keys(entries) == {"G1.3", "S.4", "S.5", "S.6", "S.8", "S.9", "F7"}
    assert known_ideation_sources(entries, {"S.4"}) == ["S.4: Seal", "[S.4] Seal", "Seal"]


@pytest.mark.parametrize(
    "entry",
    [
        "G2.5 is the balance grade",
        "source: ISO 21940-11, G2.5",
        "I4.0 roadmap 2021",
        "source: Ford, F150",
        "F150, Ford",
        "[ISO 21940 G2.5] table",
    ],
)
def test_a_source_with_a_value_that_looks_like_a_key_stays(entry: str) -> None:
    assert entry_keys([entry]) == set()
    assert known_ideation_sources([entry], ()) == without_invented([entry], ()) == [entry]


@pytest.mark.parametrize("entry", ["G1.10 Entity 10", "US123, G1.10", "Kiln study, G1.10"])
def test_a_record_that_exists_is_also_cited_without_brackets(entry: str) -> None:
    gap = CandidateGap(title="Seal", description="d", evidence=[entry, "[G9.9]"], source_model="m")

    assert entry_keys([entry], {"G1.10", "G1.1"}) == {"G1.10"}
    assert mark_unsupported([gap], "", {"G1.10"}) == [gap]


@pytest.mark.parametrize(
    ("text", "left"),
    [
        ("Seal fails [Ford (F150)]", "Seal fails [Ford (F150)]"),
        ("Seal fails [see Table S.3]", "Seal fails [see Table S.3]"),
        ("Seal fails [Part S.3]", "Seal fails [Part S.3]"),
        ("Seal fails [kiln study (F12)]", "Seal fails [kiln study]"),
        ("Seal fails [article S.99]", "Seal fails [article]"),
        ("Seal fails [Finding (F12)]", "Seal fails [Finding]"),
        ("Seal fails [part S.99]", "Seal fails [part]"),
    ],
)
def test_an_invented_key_goes_and_a_name_with_a_number_stays(text: str, left: str) -> None:
    assert with_known_keys(text, ()) == left


@pytest.mark.parametrize(
    ("entry", "ideas", "needs"),
    [
        ("[S.99, S.1, S.98] Cooling study", ["[S.1] Cooling study"], None),
        ("[S.1, S.1, S.99, S.98] b", ["[S.1, S.1] b"], None),
        ("[G1.10, G1.99, G1.12]", [], ["[G1.10, G1.12]"]),
        ("[F1, F2, G1.10]", [], ["[F1, F2, G1.10]"]),
        ("[S.1], [S.99], [S.98]", ["[S.1]"], None),
    ],
)
def test_three_keys_in_one_pair_of_brackets_are_read_one_by_one(
    entry: str, ideas: list[str], needs: list[str] | None
) -> None:
    assert known_ideation_sources([entry], {"S.1"}) == ideas
    assert without_invented([entry], {"G1.10", "G1.12"}) == (needs or [entry])


def test_a_gap_that_cites_one_real_record_among_three_is_not_called_unsupported() -> None:
    gaps = [
        CandidateGap(title="Seal", description="d", evidence=[cited], source_model="m")
        for cited in ("[F1, F88, G1.1]", "[G1.1, G9.1, G9.2]", "[F88, G9.1, G9.2]")
    ]

    marked = mark_unsupported(gaps, "- [F1] [web] Kiln", {"G1.1"})

    assert [UNSUPPORTED in gap.evidence for gap in marked] == [False, False, True]


def test_an_invented_key_with_the_number_zero_counts_inside_brackets() -> None:
    assert cited_keys("[I1.0] and [S.1, S.0]") == {"I1.0", "S.1", "S.0"}
    assert without_keys("Heat [I1.0] leaves [S.1, S.0].") == "Heat leaves."


@pytest.mark.parametrize(
    ("text", "rest"),
    [
        ("Contradicted by [S.1] and [I2.1].", "Contradicted by."),
        ("Rests on [S.1], [S.2] or [G1.4], which is weak", "Rests on, which is weak"),
        ("Covered by US1234567 [F2; G1.3]", "Covered by US1234567"),
        ("Seen ([S.9], [S.8]) there", "Seen there"),
        ("As [S.9][S.8] and [S.7] [S.6] show", "As show"),
        ("Rests on [S.1], [S.2], and [S.3].", "Rests on."),
        ("First line [F1]\n\n- [S.1] a pipe\n- a fin [F2]", "First line\n\n- a pipe\n- a fin"),
    ],
)
def test_the_words_and_lines_of_a_text_stay_when_every_key_goes(text: str, rest: str) -> None:
    assert without_keys(text) == rest


def test_a_joining_word_goes_with_the_key_that_it_led_to() -> None:
    text = "As [S.1] and [S.7] show, and [S.7] or [S.1].\n- a pipe or [S.7]\nHeat and [S.7] cold"

    assert with_known_keys(text, {"S.1"}) == ("As [S.1] show, and [S.1].\n- a pipe\nHeat and cold")


@pytest.mark.parametrize(
    ("text", "rest"),
    [
        ("See [S.1], [S.77].", "See [S.1]."),
        ("See [S.1]; [S.77], [S.78]!", "See [S.1]!"),
        ("See [S.1], [S.77]?", "See [S.1]?"),
        ("See [S.1], [S.77], then compare.", "See [S.1], then compare."),
        ("Seals [S.1 and S.99] fail", "Seals [S.1] fail"),
        ("Seals [S.99 or S.1; S.98] fail", "Seals [S.1] fail"),
        ("Seals [see S.1, S.99] fail", "Seals [see S.1] fail"),
        ("Seals [see S.99] fail", "Seals fail"),
        ("Seals [based on S.99] or [evidence: S.98] fail", "Seals fail"),
        ("Seals [Kiln study S.99] fail", "Seals [Kiln study] fail"),
        ("Seals [Acme 2021, S.99] fail", "Seals [Acme 2021] fail"),
        ("Seals [S.99, AT&T datasheet; S.98] fail", "Seals [AT&T datasheet] fail"),
        ("Seals [Smith and Jones 2021, S.99] fail", "Seals [Smith and Jones 2021] fail"),
        ("Seals [S.1: Kiln; S.99: Other] fail", "Seals [S.1: Kiln; Other] fail"),
        ("Seals [S.99 and A/B test-S.98 S.1] fail", "Seals [A/B test, S.1] fail"),
        ("Seals [S.1 S.98 [S.99]] fail", "Seals [S.1] fail"),
        ("Seals [[S.99], [S.98]] or [[S.97], S.1] fail", "Seals [S.1] fail"),
        ("Seals [S.1, [S.96]] fail", "Seals [S.1] fail"),
        ("Seals [Battery \u2192 Pack (S.99, S.98)] fail", "Seals [Battery \u2192 Pack] fail"),
        ("Seals [Kiln (S.99, S.1; S.98) study] fail", "Seals [Kiln (S.1) study] fail"),
        ("Seals [Kiln S.99 study] fail", "Seals [Kiln study] fail"),
        ("Seals fail. [S.99]. Pumps [S.99] too.", "Seals fail. Pumps too."),
        ("Seals [cf. S.99] or [S.99.] or [[S.99]] fail", "Seals fail"),
    ],
)
def test_the_real_key_and_the_words_beside_an_invented_key_stay(text: str, rest: str) -> None:
    assert with_known_keys(text, {"S.1"}) == rest


def test_a_finding_stays_a_finding_when_the_end_of_its_range_goes() -> None:
    text = with_known_keys("Seals [F7\u2013F9 and Smith 2021] fail", {"F7"})

    assert text == "Seals [F7 and Smith 2021] fail"
    assert cited_keys(text) == {"F7"}


def test_a_question_keeps_its_finding_and_loses_its_graph_records() -> None:
    assert without_record_keys("[F2, G1.3] Access decides it [S.4].") == "[F2] Access decides it."
    assert without_record_keys("Access [F2 [S.4]] decides it") == "Access [F2] decides it"


def test_a_source_with_text_of_its_own_stays_without_the_invented_key() -> None:
    entries = [
        "US1234567 [G9.9]",
        "source: Acme datasheet 2021 [G9.9]",
        "[F2] Smith 2021 [G9.9]",
        "[F2, G9.9] Smith 2021",
        "[G9.9] Invented record",
        "[G1.1] Real record",
    ]

    assert without_invented(entries, {"G1.1"}) == [
        "US1234567",
        "source: Acme datasheet 2021",
        "[F2] Smith 2021",
        "[F2] Smith 2021",
        "[G1.1] Real record",
    ]


def test_a_proposal_names_only_records_that_its_own_council_issued() -> None:
    entries = [
        "[S.1] Real",
        "[S.9] Invented",
        "[G1.3] A record of the gap council",
        "[G9.9, S.1] Real as well",
        "[F7]",
        "[F7] Smith 2021",
        "US1234567 [I1.9]",
        "source: Table S.3 of a study",
    ]

    assert known_ideation_sources(entries, {"S.1"}) == [
        "[S.1] Real",
        "[S.1] Real as well",
        "Smith 2021",
        "US1234567",
        "source: Table S.3 of a study",
    ]


@pytest.mark.parametrize("cited", ["S.9", "S.1, S.9", "I1.2; F7", "G2.3", "F7"])
def test_a_document_that_cites_in_square_brackets_gets_round_ones(cited: str) -> None:
    assert quoted(f"As [{cited}] and [the note] say") == f'"As ({cited}) and [the note] say"'


@pytest.mark.parametrize("text", ["[[S.9]]", "[a [S.9] b]", "[S.9 [note [F7, G1.2]]]"])
def test_nested_brackets_of_a_document_hold_no_citation(text: str) -> None:
    assert cited_keys(quoted(text)) == set()


def test_only_records_that_start_a_line_of_a_view_count_as_shown() -> None:
    view = (
        'Need 1\n- [S.1] "a" -> "b"\n- Also found for this need: [S.2]\n'
        '  Source "cv": quoted at [S.3]\n- [I1.4] Source "Doc": "text"\n- [Note] text'
    )

    assert shown_keys(view) == {"S.1", "I1.4"}


@pytest.mark.parametrize("ending", [".", "!", "?"])
@pytest.mark.parametrize(
    "join", [", ", "; ", ", and ", " or ", " and ", ", or ", "; and ", ",and "]
)
@pytest.mark.parametrize("space", ["", " ", "\t", "\u00a0"])
def test_unknown_final_source_leaves_no_separator_in_text_or_provenance(
    ending: str, join: str, space: str
) -> None:
    known = {"S.1", "S.2"}
    start = "See [S.1], [S.2]"
    text = start + space + join + space + "[S.77]" + space + ending
    assert with_known_keys(text, known) == start + ending
    assert known_ideation_sources([text], known) == [start + ending]


@pytest.mark.parametrize("between", [",\u00a0", " AND ", "; or ", ",\tAnd ", " OR ", "\u2003"])
@pytest.mark.parametrize("start", [", ", "; and ", ",\u00a0OR ", "\tand "])
@pytest.mark.parametrize("end", [".", " !", "\u00a0?"])
def test_runs_of_unknown_citations_take_their_separators(
    between: str, start: str, end: str
) -> None:
    text = "See [S.1]" + start + "[S.77]" + between + "[S.78]" + end
    expected = "See [S.1]" + end.strip()
    assert with_known_keys(text, {"S.1"}) == expected
    assert known_ideation_sources([text], {"S.1"}) == [expected]


@pytest.mark.parametrize("label", ["Portland, OR", "logic gate AND", "[Portland], OR", "vendor Or"])
def test_words_outside_a_citation_list_stay(label: str) -> None:
    start = "See [S.1] published in " + label
    text = start + " [S.77]."
    assert with_known_keys(text, {"S.1"}) == start + "."
    assert known_ideation_sources([text], {"S.1"}) == [start + "."]
