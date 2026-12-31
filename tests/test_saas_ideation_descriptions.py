"""Explanations of groups in durable ideation: only on request, and each place used once."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from _community_fakes import handles
from _durable_fakes import FakeDurableContext
from _gap_traversal_helpers import say, use
from _ideation_council_helpers import ROLES, IdeationModels, cite_own, one_idea
from _ideation_job_helpers import Job, ideation_job
from _saas_stage_fakes import CuttingContext
from _small_graph import SmallGraph

from whitespace.orchestration._council_common import AllCouncilMembersFailedError


def _fifty_groups() -> SmallGraph:
    graph = SmallGraph()
    for n in range(50):
        graph.entity(f"a{n:02}", f"Alloy{n:02}")
        graph.entity(f"b{n:02}", f"Coating{n:02}")
        graph.fact(f"f{n:02}", f"a{n:02}", f"b{n:02}", f"Alloy{n:02} limits Coating{n:02}.")
    return graph


@pytest.fixture
def job(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Job:
    return ideation_job(monkeypatch, request, IdeationModels(), _fifty_groups())


def _asks(*numbers: int) -> Any:
    """Find the groups with these numbers, then ask for an explanation of each."""

    def turn(_role: str, number: int, last: str) -> Any:
        if number == 1:
            words = " ".join(f"Alloy{n:02}" for n in numbers)
            return use(("search_communities", {"query": words}))
        if number == 2:
            found = list(dict.fromkeys(handles(last, "community")))[: len(numbers)]
            return use(*(("describe_community", {"community": handle}) for handle in found))
        return say("Done.")

    return turn


def _found(job: Job, role: str) -> list[str]:
    """How each request of a member for an explanation ended."""
    actions = job.drafted()["evidence_by_role"][role]["actions"]
    return [a["found"].strip(" ()") for a in actions if a["tool"] == "describe_community"]


def _claims(job: Job) -> list[str]:
    return [name for name in job.names("/descriptions/") if name.endswith("claim.json")]


def test_fifty_groups_cost_nothing_until_one_is_asked_about(job: Job) -> None:
    job.run.models.turn = lambda _role, number, _last: (
        use(("search_communities", {"query": "Alloy07"})) if number == 1 else say("Done.")
    )

    job.ideate(FakeDurableContext(), confirmed=False)
    assert job.run.explorer.prepared == []
    job.ideate(FakeDurableContext())
    job.ideate(FakeDurableContext())

    assert job.run.models.of("explain") == []
    assert len(job.run.models.of("CandidateIdeas")) == 3
    (group,) = job.names("/communities/output")
    assert "b49" in str(job.bucket.objects[group])


def test_three_ideators_with_handles_of_their_own_share_one_request(job: Job) -> None:
    job.run.models.turn = _asks(7)

    job.ideate(FakeDurableContext())

    assert len(job.run.models.of("explain")) == len(_claims(job)) == 1
    assert [_found(job, role) for role in ROLES] == [["described"]] * 3


def test_a_used_up_ideator_keeps_its_leads_and_the_others_their_places(job: Job) -> None:
    done = asyncio.Event()

    async def turn(role: str, number: int, last: str) -> Any:
        if role == ROLES[0]:
            if number == 3:
                done.set()
            return _asks(1, 2, 3, 4, 5)(role, number, last)
        if role == ROLES[1]:
            await done.wait()
            return _asks(1, 6)(role, number, last)
        return say("")

    job.run.models.turn = turn
    job.run.models.draft = cite_own

    job.ideate(FakeDurableContext())

    assert _found(job, ROLES[0]) == ["described"] * 4 + ["budget_exhausted"]
    assert _found(job, ROLES[1]) == ["described"] * 2
    assert len(job.run.models.of("explain")) == len(_claims(job)) == 5
    told = job.run.models.of("explore", ROLES[0])[-1][-1]["content"]
    assert "has used up its explanations" in told and "Alloy05 limits Coating05." in told
    assert len(job.drafted()["candidates"]) == 3


def test_a_council_that_starts_again_asks_for_nothing_twice(job: Job) -> None:
    job.run.models.turn = _asks(1, 2, 3, 4)
    job.run.models.draft = lambda *_a: RuntimeError("down")
    with pytest.raises(AllCouncilMembersFailedError):
        job.ideate(FakeDurableContext())
    claims = _claims(job)

    job.run.models.draft = one_idea
    job.run.models.calls.clear()
    job.ideate(CuttingContext(job.bucket, {"ideation_first-0-0"}))

    assert job.run.models.of("explain") == []
    assert _claims(job) == claims
    assert len(claims) == 4
    assert _found(job, ROLES[2]) == ["described"] * 4


def test_a_later_call_has_an_allowance_of_its_own(job: Job) -> None:
    job.run.models.turn = _asks(1, 2, 3, 4)

    job.ideate(FakeDurableContext())
    job.run.models.calls.clear()
    job.ideate(FakeDurableContext(), "1-0")

    assert len(job.run.models.of("explain")) == 4
    assert len(_claims(job)) == 8


def test_a_request_that_was_cut_off_keeps_its_place_and_the_drafts_go_on(job: Job) -> None:
    job.run.models.turn = _asks(1)
    job.run.models.draft = lambda *_a: RuntimeError("down")
    with pytest.raises(AllCouncilMembersFailedError):
        job.ideate(FakeDurableContext())
    (result,) = [n for n in job.names("/descriptions/") if n.endswith("result.json")]
    del job.bucket.objects[result]
    (claim,) = _claims(job)
    saved = json.loads(json.loads(job.bucket.objects[claim]))
    job.bucket.objects[claim] = json.dumps(json.dumps({**saved, "expires": 1.0})).encode()

    job.run.models.draft = one_idea
    job.run.models.calls.clear()
    job.ideate(FakeDurableContext())

    assert job.run.models.of("explain") == []
    assert _claims(job) == [claim]
    assert _found(job, ROLES[0]) == ["deadline"]
    assert "[S.2]" in job.run.models.asked("CandidateIdeas")


def test_the_second_half_asks_for_no_explanation(job: Job) -> None:
    job.run.models.turn = _asks(1)
    job.ideate(FakeDurableContext())
    job.run.models.calls.clear()

    context = FakeDurableContext()
    job.ideate(context)

    assert context.step_calls[-1] == "ideation_finish-0-0"
    assert job.run.models.of("explain") == job.run.models.of("explore") == []
