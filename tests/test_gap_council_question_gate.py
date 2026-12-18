"""The question gate in the gap council: it asks only in the first half with questions on."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from _gap_halves_helpers import Council, make_halves_council

from whitespace.agents.council.question_gate import QuestionGate
from whitespace.orchestration.gap_council_graph import GapCouncilGraph
from whitespace.schemas.question import GateDecision, QuestionRecord


@pytest.fixture
def council() -> Council:
    return make_halves_council()


def _asking_gate(council: Council) -> tuple[MagicMock, QuestionRecord]:
    gate = MagicMock(spec=QuestionGate)
    record = QuestionRecord(
        question_id="q-1",
        run_id="run-1",
        stage="gap",
        purpose="unlock",
        question="Is waste heat available?",
        hypothesis="Heat is available",
        rationale="Determines whether recovery is possible",
        asker_role="gap_identifier_1",
        asked=True,
        created_at=datetime(2026, 9, 24, tzinfo=UTC),
    )
    gate.judge = AsyncMock(return_value=GateDecision(ask=True, questions=[record], reasoning=""))
    council.research.deduplicator.similarity_matrix = AsyncMock(return_value=[[1.0]])
    return gate, record


async def test_first_half_with_questions_on_returns_the_asked_question(council: Council) -> None:
    gate, record = _asking_gate(council)
    graph = GapCouncilGraph(
        [council.identifier], council.critic, council.synthesiser, council.research, gate
    )

    state = await graph.run_first_half({**council.initial, "questions_enabled": True})

    assert state["pending_questions"] == [record]


async def test_first_half_without_the_switch_does_not_ask(council: Council) -> None:
    gate, _ = _asking_gate(council)
    graph = GapCouncilGraph(
        [council.identifier], council.critic, council.synthesiser, council.research, gate
    )

    state = await graph.run_first_half(council.initial)

    gate.judge.assert_not_awaited()
    assert state["pending_questions"] == []


async def test_run_with_a_gate_returns_needs_without_asking(council: Council) -> None:
    gate, _ = _asking_gate(council)
    graph = GapCouncilGraph(
        [council.identifier], council.critic, council.synthesiser, council.research, gate
    )

    needs, _ = await graph.run(council.initial["profile"], council.initial["domain"])

    assert needs == [council.need]
    gate.judge.assert_not_awaited()
    council.critic.run.assert_awaited()
