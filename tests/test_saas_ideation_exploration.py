"""SaaS ideation: the graph is grouped in a step of its own, and every idea keeps its records."""

from __future__ import annotations

from typing import Any

import pytest
from _community_fakes import handles
from _durable_fakes import FakeDurableContext
from _gap_traversal_helpers import say, use
from _ideation_council_helpers import ROLES, IdeationModels, cite_own, verdict
from _ideation_job_helpers import Job, ideation_job
from _saas_stage_fakes import CuttingContext

from whitespace.agents._community_context import prepare_communities
from whitespace.retrieval_errors import CheckpointIntegrityError, GroupingFailed

_CALLS = "stage-state/u1/job-1/retrieval/v1/ideation/"


def _look(_role: str, number: int, last: str) -> Any:
    """Search the groups, then ask for an explanation of the first one."""
    if number == 1:
        return use(("search_graph", {"query": "crack"}), ("search_communities", {"query": "heat"}))
    found = handles(last, "community")
    if number == 2 and found:
        return use(("describe_community", {"community": found[0]}))
    return say("Done.")


@pytest.fixture
def job(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Job:
    models = IdeationModels(turn=_look, draft=cite_own, sources=[f"{ROLES[0]}-1"])
    models.judge = lambda _round: [verdict(f"{role}-1") for role in ROLES]
    return ideation_job(monkeypatch, request, models)


def test_the_ideators_explore_the_groups_of_the_step_before(job: Job) -> None:
    context = CuttingContext(job.bucket)

    session = job.ideate(context)

    assert context.step_calls == [
        "ideation_select-0-0",
        "ideation_retrieve-0-0_1",
        "ideation_communities-0-0",
        "ideation_first-0-0",
        "ideation_finish-0-0",
    ]
    assert context._journal["ideation_communities-0-0"] == {"grouped": True}
    assert [(s.job, s.council, s.call) for s in job.run.explorer.prepared] == [
        ("job-1", "ideation", "0-0")
    ]
    assert session["proposal_count"] == 1
    state = job.drafted()
    assert [state["evidence_by_role"][role]["code"] for role in ROLES] == ["I1", "I2", "I3"]
    assert {a["status"] for a in state["evidence_by_role"][ROLES[0]]["actions"]} == {"ok"}
    assert "It builds on [I1.1]." in state["candidates"][0]["description"]
    assert "council member I1" in job.run.models.asked("IdeaCriticReport")


@pytest.mark.parametrize("cut", ["ideation_communities-0-0", "ideation_first-0-0"])
def test_a_step_cut_after_its_writes_groups_and_drafts_once(job: Job, cut: str) -> None:
    job.ideate(CuttingContext(job.bucket, {cut}))

    assert len(job.names("/communities/output")) == 1
    assert len(job.run.models.of("explain")) == 1
    assert len(job.run.models.of("CandidateIdeas")) == 3


def test_a_kept_first_half_needs_no_groups_and_no_graph(job: Job) -> None:
    first = FakeDurableContext()
    job.ideate(first)
    prepared, reads = len(job.run.explorer.prepared), len(job.run.graph.reads)
    asked = len(job.run.models.of("explore"))

    context = FakeDurableContext()
    job.ideate(context)

    assert context.step_calls == ["ideation_select-0-0", "ideation_finish-0-0"]
    assert len(job.run.explorer.prepared) == prepared
    assert len(job.run.graph.reads) == reads
    assert len(job.run.models.of("explore")) == asked


def test_a_first_half_kept_by_another_attempt_ends_the_grouping(job: Job) -> None:
    import _runtime
    from _deadline import Deadline
    from _ideation_step import _ideation_communities_action

    job.ideate(FakeDurableContext())
    prepared = len(job.run.explorer.prepared)

    result = _runtime.run(_ideation_communities_action("job-1", "0-0", Deadline(120)))

    assert result == {}
    assert len(job.run.explorer.prepared) == prepared


def test_the_second_half_reads_no_graph(job: Job) -> None:
    class Down(FakeDurableContext):
        def step(self, fn: Any, *, name: str, config: Any = None) -> Any:
            if name.startswith("ideation_finish"):
                job.run.graph.error = ConnectionError("down")
            return super().step(fn, name=name, config=config)

    assert job.ideate(Down())["proposal_count"] == 1


def test_two_calls_of_one_job_have_their_own_groups(job: Job) -> None:
    job.ideate(FakeDurableContext())
    job.run.models.calls.clear()
    job.ideate(FakeDurableContext(), "1-0")

    groups = [key.removeprefix(_CALLS) for key in job.names("/communities/manifest")]
    assert groups == ["0-0/communities/manifest.json", "1-0/communities/manifest.json"]
    assert [scope.call for scope in job.run.explorer.prepared] == ["0-0", "1-0"]


def test_the_council_does_not_start_without_the_step_that_groups(
    job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    import _ideation_step

    async def skipped(*_args: Any) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(_ideation_step, "_ideation_communities_action", skipped)

    with pytest.raises(CheckpointIntegrityError):
        job.ideate(FakeDurableContext())
    assert job.run.models.calls == []


def test_a_graph_that_cannot_be_grouped_still_gives_ideas(job: Job) -> None:
    async def saved_reason(scope: Any, store: Any, *, seconds: float = 75.0) -> Any:
        async def fails(_neighbours: Any, _seconds: float) -> Any:
            raise GroupingFailed("worker_failed")

        return await prepare_communities(
            job.run.graph.tools(), scope, store, seconds=seconds, group=fails
        )

    job.run.explorer.prepare = saved_reason  # type: ignore[method-assign]

    session = job.ideate(FakeDurableContext())

    assert session["proposal_count"] == 1
    assert "not available" in job.run.models.asked("CandidateIdeas")
