"""The user's answers reach the gap critic, the revising identifier and the synthesiser."""

from __future__ import annotations

from typing import Any

from _gap_council_helpers import RefineRouter, keep_all, make_council, make_mid_state, make_record

from whitespace.schemas.critique import CandidateLike, CriticAssessment, CriticReport
from whitespace.schemas.question import UserAnswer

_ANSWERS_SECTION = (
    "## USER ANSWERS (this run)\n\n"
    "- [Q1] Question: Question q-1?\n"
    "  Our hypothesis: Hypothesis q-1\n"
    "  Answer: Exhaust is 400C"
)
_ANSWERS = [UserAnswer(question_id="q-1", status="answered", answer="Exhaust is 400C")]


async def test_critic_evidence_ends_with_the_answers_when_findings_are_long() -> None:
    council = make_council(RefineRouter())
    state = {**make_mid_state([make_record("q-1")]), "findings_text": "x" * 50000}

    await council.graph.run_second_half(state, _ANSWERS)

    assert council.critic.run.await_args is not None
    evidence = council.critic.run.await_args.kwargs["evidence"]
    assert evidence.endswith(_ANSWERS_SECTION)
    assert evidence.startswith("x" * 30000)
    assert len(evidence) <= 40000 + len("\n\n" + _ANSWERS_SECTION)


def _delegate_once() -> Any:
    calls = {"n": 0}

    def report(candidates: list[CandidateLike], *args: Any, **kwargs: Any) -> CriticReport:
        calls["n"] += 1
        if calls["n"] > 1:
            return keep_all(candidates)
        first = candidates[0].candidate_id
        return CriticReport(
            assessments=[
                CriticAssessment(
                    candidate_id=first,
                    verdict="delegate_back",
                    scores={"specificity": 4},
                    feedback_for_originator="Name the heat exchanger",
                )
            ],
            ranking=[first],
        )

    return report


def _revision_messages(router: RefineRouter) -> list[str]:
    return [
        call["messages"][1]["content"]
        for call in router.calls
        if call["response_format"]["json_schema"]["name"] == "RevisedCandidateGaps"
    ]


async def test_answers_reach_the_revision_and_the_synthesiser() -> None:
    council = make_council(RefineRouter())
    council.critic.run.side_effect = _delegate_once()

    await council.graph.run_second_half(make_mid_state([make_record("q-1")]), _ANSWERS)

    revisions = _revision_messages(council.router)
    assert len(revisions) == 1
    assert "- [Q1] Question: Question q-1?" in revisions[0]
    assert "  Answer: Exhaust is 400C" in revisions[0]
    assert council.synthesiser.run.await_args is not None
    assert council.synthesiser.run.await_args.args[2].endswith(_ANSWERS_SECTION)


async def test_without_answers_no_message_carries_an_answers_section() -> None:
    council = make_council(RefineRouter())
    council.critic.run.side_effect = _delegate_once()

    await council.graph.run_second_half(make_mid_state([make_record("q-1")]))

    assert council.critic.run.await_args is not None
    assert "USER ANSWERS" not in council.critic.run.await_args.kwargs["evidence"]
    revisions = _revision_messages(council.router)
    assert len(revisions) == 1
    assert "USER ANSWERS" not in revisions[0]
    assert council.synthesiser.run.await_args is not None
    assert "USER ANSWERS" not in council.synthesiser.run.await_args.args[2]
