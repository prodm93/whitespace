"""Gap council stage boundaries and composed execution."""

from __future__ import annotations

import pytest
from _gap_halves_helpers import Council, make_halves_council, report

from whitespace.orchestration.gap_council_graph import GapCouncilGraph
from whitespace.schemas.critique import Verdict
from whitespace.schemas.ontology import OntologyDefinition


@pytest.fixture
def council() -> Council:
    return make_halves_council()


async def test_first_half_preserves_evidence_and_stops_before_critique(council: Council) -> None:
    state = await council.graph.run_first_half(council.initial)

    council.critic.run.assert_not_awaited()
    council.synthesiser.run.assert_not_awaited()
    council.research.ingest.assert_awaited_once_with(
        ["profile.pdf"], [], OntologyDefinition(), run_id="run-1"
    )
    assert state["run_memory"] == council.initial["run_memory"]
    assert state["findings_by_role"] == {"gap_identifier_1": "Graph evidence"}
    assert state["proposed_questions"][0].related_candidate_id == "gap_identifier_1-1"
    assert state["gate_flags"] == {"gap_identifier_1-1": "near prior work"}
    assert state["pending_questions"] == []
    assert state["report"] is None
    assert state["revision_round"] == 0


async def test_second_half_uses_supplied_state_without_research(council: Council) -> None:
    state = await council.graph.run_first_half(council.initial)
    restored = GapCouncilGraph(
        [council.identifier], council.critic, council.synthesiser, council.research
    )

    assert await restored.run_second_half(state) == ([council.need], [])

    council.identifier.craft_queries.assert_awaited_once()
    council.identifier.run.assert_awaited_once()
    council.research.research.assert_awaited_once()
    council.research.ingest.assert_awaited_once()
    council.critic.run.assert_awaited_once()
    evidence = council.critic.run.call_args.kwargs["evidence"]
    assert "Graph evidence" in evidence
    assert "near prior work" in evidence
    council.research.record_discards.assert_not_awaited()


@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize("verdict,revisions", [("keep", 0), ("delegate_back", 2)])
async def test_composed_council_keeps_revision_limit(
    council: Council, split: bool, verdict: Verdict, revisions: int
) -> None:
    council.critic.run.return_value = report(verdict)
    if split:
        state = await council.graph.run_first_half(council.initial)
        result, discards = await council.graph.run_second_half(state)
    else:
        result, discards = await council.graph.run(
            council.initial["profile"],
            council.initial["domain"],
            council.initial["doc_paths"],
            keep_findings=True,
            run_id="run-1",
            run_memory=council.initial["run_memory"],
        )

    assert result == [council.need]
    assert discards == []
    assert council.critic.run.await_count == revisions + 1
    assert council.identifier.revise.await_count == revisions
    council.identifier.run.assert_awaited_once()
    council.research.ingest.assert_awaited_once()
    resolved = council.synthesiser.run.call_args.args[1]
    assert resolved.assessments[0].verdict == "keep"
    assert resolved.ranking == ["gap_identifier_1-1"]
