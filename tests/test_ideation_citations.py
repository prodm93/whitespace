"""Record keys in ideas: kept with their records to the proposal, and never invented."""

from __future__ import annotations

from typing import Any

import pytest
from _ideation_council_helpers import (
    ROLES,
    IdeationModels,
    IdeationRun,
    cite_own,
    idea,
    ideation,
    verdict,
)
from test_ideation_refine import _record

from whitespace.agents._citations import (
    cited_keys,
    known_ideation_sources,
    with_known_keys,
    without_keys,
)
from whitespace.orchestration._ideation_council_state import IdeationCouncilState
from whitespace.orchestration._ideation_views import council_context
from whitespace.retrieval_errors import CheckpointIntegrityError
from whitespace.schemas.question import UserAnswer

IDS = [f"{role}-1" for role in ROLES]


async def _drafted(models: IdeationModels) -> tuple[IdeationRun, IdeationCouncilState]:
    """Each ideator has found a fact of its own that the search for the needs did not."""
    run = ideation(models)
    state = await run.initial(negatives="\n\n## ALREADY\n\n- old idea")
    run.graph.fact("late", "crack", "tim", "Ceramic Cracking opens Thermal Interface.")
    return run, await run.council.run_first_half(state)


def _records_of(text: str) -> list[str]:
    return [f"I{n}" for n in (1, 2, 3) if f"### Graph records of council member I{n}" in text]


async def test_a_draft_loses_keys_that_its_ideator_was_not_shown() -> None:
    models = IdeationModels(draft=lambda *_a: [idea("Pipe", "S.1", "S.9", "I1.1", "I2.1")])

    _, state = await _drafted(models)

    assert [c.description for c in state["candidates"]] == [
        "Pipe moves heat. It builds on [S.1, I1.1].",
        "Pipe moves heat. It builds on [S.1, I2.1].",
        "Pipe moves heat. It builds on [S.1].",
    ]


async def test_a_reworked_idea_is_checked_again() -> None:
    decision = {"candidate_id": IDS[0], "action": "modify", "revised_title": "New"}
    rework = {**decision, "revised_description": "Better [I1.1, I1.7]."}
    models = IdeationModels(
        draft=cite_own,
        novelty=lambda role, round_no: [rework] if (role, round_no) == (ROLES[0], 1) else [],
    )

    _, state = await _drafted(models)

    assert state["candidates"][0].description == "Better [I1.1]."


async def test_refinement_revision_and_critique_read_the_right_records() -> None:
    def judge(round_no: int) -> list[dict[str, Any]]:
        if round_no > 1:
            return [verdict(i) for i in IDS]
        back = {"verdict": "delegate_back", "feedback_for_originator": "Go deeper"}
        return [verdict(IDS[0], **back), *(verdict(i) for i in IDS[1:])]

    models = IdeationModels(draft=cite_own, judge=judge)
    models.refined = [idea("Refined", "I1.1", "I1.8")]
    models.revised = [idea("Revised", "I1.1", "S.2", "I3.1")]
    run, state = await _drafted(models)
    state["pending_questions"] = [_record("unlock", IDS[0])]
    answers = [
        UserAnswer(question_id=_record().question_id, status="answered", answer="Pouch cells")
    ]

    await run.finish(state, answers)

    refine, revise = models.asked("RefinedCandidateIdeas"), models.asked("RevisedCandidateIdeas")
    critic = models.of("IdeaCriticReport")
    assert [_records_of(text) for text in (refine, revise)] == [["I1"], ["I1"]]
    assert "Need 1" in refine and "Need 1" in revise and "Pouch cells" in revise
    assert _records_of(critic[0][1]["content"]) == ["I1", "I2", "I3"]
    assert "Refined moves heat. It builds on [I1.1]." in critic[0][1]["content"]
    assert "Revised moves heat. It builds on [I1.1, S.2]." in critic[1][1]["content"]
    texts = [refine, revise, *(m[1]["content"] for m in critic), models.asked("IdeationProposals")]
    for text in texts:
        assert text.count("## ALREADY") == 1
        assert text.count("[I1.1] ") == 1


async def test_a_record_that_an_idea_names_without_brackets_comes_first_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, state = await _drafted(IdeationModels(draft=cite_own))
    first: list[set[str]] = []

    def render(_pack: Any, _members: Any, cited: set[str]) -> str:
        first.append(cited)
        return ""

    monkeypatch.setattr("whitespace.orchestration._ideation_views.render_pack", render)

    council_context(state, {ROLES[0]}, ["Builds on I1.1 and [S.1], not on I1.99."])

    assert first == [{"I1.1", "S.1"}]


async def test_the_writer_has_the_records_of_a_merge_and_no_others() -> None:
    merged = {"merge_with": [IDS[2]], "merged_description": "Both [I1.1, I3.1]."}
    models = IdeationModels(
        draft=cite_own,
        judge=lambda _round: [
            verdict(IDS[0], **merged),
            verdict(IDS[1], verdict="kill"),
            verdict(IDS[2]),
        ],
        provenance=[
            "[I1.1] Cracks open",
            "[I2.1] Not used",
            "[I3.1, I3.4] Partner",
            "[S.1]",
            "[S.44] Invented",
            "source: Table S.3 of a study",
        ],
        sources=[IDS[0]],
    )
    run, state = await _drafted(models)

    (proposal,), discards = await run.finish(state)

    assert _records_of(models.asked("IdeationProposals")) == ["I1", "I3"]
    assert proposal.provenance == [
        "[I1.1] Cracks open",
        "[I3.1] Partner",
        "[S.1]",
        "source: Table S.3 of a study",
    ]
    assert proposal.technical_approach == "Pipes carry heat away."
    assert [d["description"] for d in discards] == ["Idea 2 moves heat. It builds on."]


async def test_a_proposal_without_a_merge_keeps_only_its_own_roles_keys() -> None:
    models = IdeationModels(
        draft=cite_own,
        judge=lambda _round: [verdict(i) for i in IDS],
        provenance=["[I1.1] Mine", "[I3.1] Theirs"],
        sources=[IDS[0]],
    )
    run, state = await _drafted(models)

    (proposal,), _ = await run.finish(state)

    assert proposal.provenance == ["[I1.1] Mine"]


@pytest.mark.parametrize("damage", [{ROLES[0]: {"code": 1}}, {ROLES[0]: None}, [1]])
async def test_damaged_saved_records_stop_the_run_before_any_model_call(damage: Any) -> None:
    run, state = await _drafted(IdeationModels(draft=cite_own))
    asked = len(run.models.calls)

    with pytest.raises(CheckpointIntegrityError):
        state["evidence_by_role"] = damage
        await run.finish(state)
    assert len(run.models.calls) == asked


@pytest.mark.parametrize(
    ("text", "keys"),
    [
        ("[S.1, I2.13] and I3.4.", {"S.1", "I2.13"}),
        ("[Table S.3, Fig. S.1 and section S.2 of the U.S.5 patent]", set()),
        ("[S.1.2] [XS.1] [S.x] [I2] [Q1]", set()),
    ],
)
def test_only_whole_keys_in_square_brackets_count(text: str, keys: set[str]) -> None:
    assert cited_keys(text) == keys


def test_the_layout_of_a_text_stays_when_a_key_goes() -> None:
    text = (
        "Two parts [S.9]:\n\n"
        "- [S.9] a pipe  ([S.9])\n"
        "    - nested, [S.9], [S.8], and more\n\n"
        "```\nx  =  1\n```\nEnd [S.1; S.9]."
    )

    assert with_known_keys(text, {"S.1"}) == (
        "Two parts:\n\n- a pipe\n    - nested, and more\n\n```\nx  =  1\n```\nEnd [S.1]."
    )


def test_unknown_keys_go_and_the_words_around_them_stay() -> None:
    text = "Uses [S.1; S.9] pipes [I1.4], as in [S.9] and Table S.9."

    assert with_known_keys(text, {"S.1"}) == "Uses [S.1] pipes, as in and Table S.9."
    assert known_ideation_sources(["S.9", "[S.9] text", "plain [note]", "[S.1]"], {"S.1"}) == [
        "plain [note]",
        "[S.1]",
    ]
    assert without_keys("[F2] Heat [G1.2] and [S.4]") == "Heat"
