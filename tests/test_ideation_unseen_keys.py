"""A citation names only what its author was shown, and none leaves with a rejection."""

from __future__ import annotations

import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from _ideation_council_helpers import (
    PROFILE,
    ROLES,
    IdeationModels,
    IdeationRun,
    idea,
    ideation,
    verdict,
)
from _ideation_evidence_helpers import fact, hits, need, plan_for, prepared, source
from test_ideation_refine import _record

from whitespace.agents._council_exploration import Explored
from whitespace.agents._council_reads import Facts
from whitespace.agents._ideation_evidence import PreparedIdeation
from whitespace.agents._role_ledger import RoleLedger
from whitespace.agents.council._helpers import format_needs
from whitespace.agents.council._idea_exploration import checked_draft, own_view
from whitespace.agents.council._question_proposals import parse_proposed_questions
from whitespace.orchestration._council_common import rejection
from whitespace.orchestration._ideation_council_state import (
    IdeationCouncilState,
    build_initial_ideation_state,
)
from whitespace.orchestration._memory import load_ideation_negatives
from whitespace.schemas.gap import CandidateGap
from whitespace.schemas.idea import CandidateIdea
from whitespace.schemas.question import UserAnswer

IDS = [f"{role}-1" for role in ROLES]
_TITLES = [f"need {letter}" for letter in "ABCDEFGHIJ"]


def _crowded() -> PreparedIdeation:
    """Ten needs with more facts than the evidence has room for."""
    results = [
        hits(
            *(fact(f"{n}-{r}", f"s{n}-{r}", content=f"{n} {r} " + "c" * 440) for r in range(12)),
            sources=tuple(source(f"s{n}-{r}", "words " * 60) for r in range(8)),
        )
        for n in range(len(_TITLES))
    ]
    return prepared(plan_for(*_TITLES), *results)


def _hidden(ready: PreparedIdeation) -> str:
    """The key of a real fact that the ideators were not shown."""
    shown = set(re.findall(r"^- \[(S\.\d+)\]", ready.text, re.M))
    return next(item.key for item in ready.pack.records if item.key not in shown)


async def _drafted(
    models: IdeationModels, ready: PreparedIdeation
) -> tuple[IdeationRun, IdeationCouncilState]:
    run = ideation(models)
    state = build_initial_ideation_state(
        [need(title) for title in _TITLES],
        PROFILE,
        ready.text,
        run_id="run-1",
        gap_run_id="gap-1",
        domain="cooling",
        questions_enabled=False,
        prior_idea_texts=[],
        prepared=ready,
    )
    return run, await run.council.run_first_half(state)


async def test_a_draft_cannot_cite_a_real_fact_that_was_left_out_of_its_evidence() -> None:
    ready = _crowded()
    unseen = _hidden(ready)

    _, state = await _drafted(
        IdeationModels(draft=lambda *_a: [idea("Pipe", "S.1", unseen)]), ready
    )

    assert {c.description for c in state["candidates"]} == {"Pipe moves heat. It builds on [S.1]."}


async def test_no_later_text_can_bring_an_unseen_key_into_the_proposal() -> None:
    ready = _crowded()
    unseen = _hidden(ready)

    def judge(round_no: int) -> list[dict[str, Any]]:
        if round_no == 1:
            back = {"verdict": "delegate_back", "feedback_for_originator": f"See [{unseen}, S.1]"}
            return [verdict(IDS[0], **back), *(verdict(i) for i in IDS[1:])]
        merged = {"merge_with": [IDS[1]], "merged_description": f"Both [S.1, {unseen}]."}
        grown = {"verdict": "develop_self", "developed_description": f"More [{unseen}]."}
        return [verdict(IDS[0], **merged), verdict(IDS[1]), verdict(IDS[2], **grown)]

    models = IdeationModels(judge=judge, sources=[IDS[0]])
    models.refined = [idea("Refined", "S.1", unseen)]
    models.revised = [idea("Revised", unseen, "S.1")]
    models.provenance = ["[S.1] Real", f"[{unseen}] Never shown"]
    run, state = await _drafted(models, ready)
    state["pending_questions"] = [_record("unlock", IDS[0])]
    answers = [UserAnswer(question_id=_record().question_id, status="answered", answer="Pouches")]

    (proposal,), _ = await run.finish(state, answers)

    assert proposal.provenance == ["[S.1] Real"]
    for kind in ("RevisedCandidateIdeas", "IdeaCriticReport", "IdeationProposals"):
        for messages in models.of(kind):
            assert unseen not in re.findall(r"S\.\d+", messages[1]["content"])


def test_a_record_that_only_a_tool_result_had_room_for_can_be_cited() -> None:
    ready = _crowded()
    ledger = RoleLedger("I1", {item.record.record_id: item.key for item in ready.pack.records})
    for n in range(40):
        read = Facts(records=(fact(f"own-{n}", content=f"{n} " + "c" * 440),), sources=())
        ledger.note("search_graph", "ok", f"q{n}", "", ledger.add_facts(read, 5_000)[1])
    seen = Explored(ledger.evidence("finished"), "")
    view = own_view(ready, seen)
    written = CandidateIdea(title="A", description="On [I1.40], not [I1.41].", source_model="m")
    assert "[I1.40] " not in view

    (kept,), records = checked_draft([written], view, ready, seen)

    assert kept.description == "On [I1.40], not."
    assert "I1.40" in {item["key"] for item in records["records"]}


async def test_keys_of_the_gap_run_and_of_findings_leave_the_provenance() -> None:
    models = IdeationModels(
        draft=lambda *_a: [idea("Pipe", "S.1", "G1.3", "G9.9")],
        judge=lambda _round: [verdict(i) for i in IDS],
        provenance=["[S.1] Real", "[G1.3] Old gap record", "[G9.9] Invented", "[F7]", "[F7] Smith"],
        sources=[IDS[0]],
    )
    needs = [need("Pack cooling", why_unmet="Heat stays in the pack [G1.3], as [F2] says")]
    run = ideation(models)

    (proposal,), _ = await run.finish(await run.first(needs))

    assert proposal.provenance == ["[S.1] Real", "Smith"]
    asked = [m[1]["content"] for kind in ("explore", "CandidateIdeas") for m in models.of(kind)]
    assert asked and not any(re.search(r"G1\.3|\[F2\]", text) for text in asked)


async def test_a_rejection_and_a_critique_leave_without_the_keys_of_their_run() -> None:
    kill = {"verdict": "kill", "objections": "Pipes crack, as [S.1] and [I2.1] show"}
    models = IdeationModels(
        draft=lambda role, _p: [idea(f"Pipe {role[-1]}", "S.1")],
        judge=lambda _round: [
            verdict(IDS[0], objections="Rests on [S.1] and [S.77], which is weak"),
            verdict(IDS[1], **kill),
            verdict(IDS[2]),
        ],
        sources=[IDS[0]],
    )
    run = ideation(models)

    (proposal,), discards = await run.finish(await run.first())

    assert proposal.critique_notes == "Rests on, which is weak"
    assert discards == [
        {
            "title": "Pipe 2",
            "description": "Pipe 2 moves heat. It builds on.",
            "reason": "Pipes crack, as show",
        }
    ]
    store = MagicMock()
    store.get_all_previous_proposals = AsyncMock(return_value=[])
    store.list_discards = AsyncMock(return_value=discards)
    later = ideation()
    await later.first(negatives=await load_ideation_negatives(store))
    assert "- [previously rejected: Pipes crack, as show] Pipe 2" in later.models.asked(
        "CandidateIdeas"
    )


def test_a_rejected_gap_leaves_without_the_keys_of_its_findings_and_records() -> None:
    gap = CandidateGap(
        title="Kiln sealing [F2]",
        description="Seals fail [F2, G1.3].\n\n- in kilns [G1.4]",
        source_model="m",
    )

    assert rejection(gap, "Covered by US1234567 [F7]; see [G2.1]") == {
        "title": "Kiln sealing",
        "description": "Seals fail.\n\n- in kilns",
        "reason": "Covered by US1234567; see",
    }


def test_needs_are_shown_to_the_ideators_without_the_keys_of_the_gap_run() -> None:
    text = format_needs(
        [need("Kiln [G1.1]", description="Fails [F1]", current_state="None [G2.2]", why_unmet="X")]
    )

    assert text == "1. **Kiln**: Fails\n   Current state: None\n   Why unmet: X"


def test_a_question_to_the_user_names_no_graph_record() -> None:
    asked = {
        "question": "Do you have a kiln [G1.2]?",
        "purpose": "clarify",
        "rationale": "[S.1] Access decides it [F2].",
        "hypothesis": "Yes [I1.3]",
        "related_candidate_title": "",
    }

    (question,) = parse_proposed_questions([asked], ROLES[0])

    assert (question.question, question.rationale, question.hypothesis) == (
        "Do you have a kiln?",
        "Access decides it [F2].",
        "Yes",
    )
