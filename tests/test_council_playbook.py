"""The councils' guidance carries the playbook's own cues and none of the planner's rules."""

from __future__ import annotations

import pytest

from whitespace.agents._council_playbook import canonical_cues, council_guidance
from whitespace.playbook import PLAYBOOK
from whitespace.retrieval_errors import PlaybookFormatError

_LINES = PLAYBOOK.splitlines(keepends=True)


def _ranges(*pairs: tuple[int, int]) -> str:
    """Lines of the playbook file, numbered from one."""
    return "".join("".join(_LINES[first - 1 : last]) for first, last in pairs)


def test_the_cues_are_the_playbook_text_in_its_order() -> None:
    cues = canonical_cues()

    assert [cue.splitlines()[0] for cue in cues] == [
        "### gap_analysis",
        "### skill_matching",
        "### citation_chain",
        "### entity_focused",
        "### comparison",
        "## Disambiguation guide",
    ]
    assert cues[0] == "### gap_analysis\n\n" + _ranges((122, 143))
    assert cues[1] == "### skill_matching\n\n" + _ranges((179, 199))
    assert cues[2] == "### citation_chain\n\n" + _ranges((232, 245))
    assert cues[3] == "### entity_focused\n\n" + _ranges((270, 297))
    assert cues[4] == "### comparison\n\n" + _ranges((321, 335))
    assert cues[5] == _ranges((347, 382))


def test_a_changed_sentence_reaches_the_guidance() -> None:
    old = '4. The query mentions "unmet needs" or "whitespace" or "opportunities".'
    new = "4. The query mentions a marker sentence that was edited."
    assert old in council_guidance()

    changed = council_guidance(PLAYBOOK.replace(old, new))

    assert new in changed and old not in changed


def test_the_planner_rules_are_left_out() -> None:
    guidance = council_guidance()

    for planner_text in (
        "entity_names",
        "edge_type_filter",
        "first match wins",
        "**Worked examples:**",
        "**Tie-breaking",
        "**Required parameter.**",
        "Output format",
    ):
        assert planner_text not in guidance


def test_each_cue_and_the_tool_map_appear_once() -> None:
    guidance = council_guidance()

    for cue in canonical_cues():
        assert guidance.count(cue) == 1
    assert guidance.count("## WHICH TOOL SERVES WHICH INTENT") == 1
    assert "An empty result cannot establish an unmet need." in guidance


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("### comparison\n", "### compare\n"),
        ("### comparison\n", "### comparison\n\n### comparison\n"),
        ("**Ambiguity handling.**", "**Ambiguity.**"),
        ("**Tie-breaking:** if", "Ties: if"),
        ("## Disambiguation guide\n", "## Guide\n"),
    ],
)
def test_a_missing_or_repeated_marker_is_refused(old: str, new: str) -> None:
    assert PLAYBOOK.count(old) >= 1

    with pytest.raises(PlaybookFormatError):
        council_guidance(PLAYBOOK.replace(old, new))


def test_a_section_without_its_examples_is_refused() -> None:
    start = PLAYBOOK.index("### citation_chain\n")
    end = PLAYBOOK.index("**Worked examples:**", start)
    broken = PLAYBOOK[:end] + PLAYBOOK[end:].replace("**Worked examples:**", "Examples:", 1)

    with pytest.raises(PlaybookFormatError):
        council_guidance(broken)
