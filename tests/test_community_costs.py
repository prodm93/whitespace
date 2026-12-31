"""What the council's groups cost: every request sent is counted by how it ended."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest
from _community_fakes import SCOPE, Explainer, answer, pairs_index
from _small_graph import cooling_graph

from whitespace.agents import _community_actions, _community_descriptions
from whitespace.agents._community_actions import CommunityActions, CouncilCommunities
from whitespace.agents._community_claims import Claims, DescriptionPolicy
from whitespace.agents._community_descriptions import CommunityDescriptions
from whitespace.agents._community_store import MemoryStore
from whitespace.agents._council_reads import CouncilReads
from whitespace.agents._role_ledger import RoleLedger
from whitespace.models import dispatch_guard
from whitespace.models.dispatch_guard import DispatchGuard
from whitespace.retrieval_errors import CheckpointIntegrityError
from whitespace.tools.graph._communities import CommunityIndex


def _service(index: CommunityIndex, model: Explainer) -> CommunityDescriptions:
    return CommunityDescriptions(model, index, MemoryStore(), SCOPE, DescriptionPolicy())  # type: ignore[arg-type]


async def _ask(service: CommunityDescriptions, index: CommunityIndex, *asked: Any) -> list[str]:
    """How the requests of ``(role, group, seconds)`` ended, all asked at once."""
    groups = {m.community.members[0].uuid: m.community for m in index.search("alpha", [], limit=99)}
    now = asyncio.get_running_loop().time()
    outcomes = await asyncio.gather(
        *(
            service.describe(role, groups[f"a{number:02}"], DispatchGuard(now + seconds))
            for role, number, seconds in asked
        )
    )
    return [outcome.status for outcome in outcomes]


@pytest.fixture
def short(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_community_descriptions, "_SECONDS", 0.2)
    monkeypatch.setattr(dispatch_guard, "_LEAST_SECONDS", 0.05)


@pytest.mark.usefixtures("short")
async def test_a_sent_request_without_an_answer_is_told_from_one_that_was_never_sent() -> None:
    index = pairs_index(2)
    service = _service(index, Explainer(lambda _text: asyncio.sleep(30)))

    ended = await _ask(service, index, ("G1", 0, 60), ("G2", 0, 60), ("G3", 0, 60), ("G1", 1, 0.01))

    await service.close()
    assert ended == ["deadline"] * 4
    counts = service.counts
    assert (counts["requested"], counts["deadline"]) == (4, 4)
    assert (counts["dispatched"], counts["billing_unknown"]) == (1, 1)
    assert counts["completed"] == counts["failed"] == 0
    assert counts["milliseconds"] >= 100


async def test_answered_and_failed_requests_are_counted_apart_from_unknown_ones() -> None:
    index = pairs_index(3)
    replies = {"Alpha 0": answer(), "Alpha 1": RuntimeError("All models failed"), "Alpha 2": "bad"}
    service = _service(
        index, Explainer(lambda text: next(r for name, r in replies.items() if name in text))
    )

    ended = await _ask(service, index, *(("G1", number, 60) for number in range(3)))

    assert ended == ["described", "generation_failed", "invalid_response"]
    counts = service.counts
    assert (counts["dispatched"], counts["completed"], counts["failed"]) == (3, 2, 1)
    assert counts["billing_unknown"] == 0
    assert (counts["input_tokens"], counts["output_tokens"]) == (200, 40)


async def test_requests_that_the_end_of_the_council_stops_have_unknown_billing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    index = pairs_index(1)
    model = Explainer(lambda _text: asyncio.sleep(30))
    service = _service(index, model)
    waiting = asyncio.create_task(_ask(service, index, ("G1", 0, 60)))
    while not model.requests:
        await asyncio.sleep(0)

    with caplog.at_level(logging.INFO, logger=_community_descriptions.__name__):
        await service.close()
    await asyncio.gather(waiting, return_exceptions=True)

    assert service.counts["billing_unknown"] == 1
    (line,) = [r.getMessage() for r in caplog.records if "Descriptions of groups" in r.getMessage()]
    assert "'billing_unknown': 1" in line and "'dispatched': 1" in line
    assert "Alpha" not in line and SCOPE.owner not in line and SCOPE.job not in line


async def test_a_place_taken_too_late_to_ask_the_model_costs_nothing() -> None:
    index, model, now = pairs_index(1), Explainer(), [1_000.0]

    class Slow(MemoryStore):
        async def create(self, name: str, text: str) -> bool:
            now[0] += 6.0 if "claim" in name else 0.0
            return await super().create(name, text)

    service = CommunityDescriptions(
        model,  # type: ignore[arg-type]
        index,
        Slow(),
        SCOPE,
        DescriptionPolicy(),
        clock=lambda: now[0],
    )
    (group,) = (match.community for match in index.search("alpha", [], limit=1))

    outcome = await service.describe("G1", group, DispatchGuard(now[0] + 60, clock=lambda: now[0]))

    assert outcome.status == "deadline" and model.requests == []
    assert service.counts == {"requested": 1, "reserved": 1, "deadline": 1}


async def test_a_fault_of_the_program_is_not_reported_as_a_failed_model() -> None:
    index = pairs_index(1)
    service = _service(index, Explainer(lambda _text: KeyError("generator")))

    with pytest.raises(KeyError):
        await _ask(service, index, ("G1", 0, 60))


@pytest.mark.parametrize("answers", [True, False])
async def test_every_search_by_meaning_counts_its_embedding(
    answers: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_community_actions, "_HIT_SECONDS", 0.05)
    graph, index = cooling_graph(), pairs_index(1)
    if not answers:
        graph.wait = lambda: asyncio.sleep(30)
    service = _service(index, Explainer())
    actions = CommunityActions(
        CouncilCommunities(index, service), CouncilReads(graph.tools(), "u1"), RoleLedger("G1")
    )

    await asyncio.gather(*(actions.search("search_communities", q) for q in ("one", "two")))

    assert service.counts == {"embedding_inputs": 2}


class _Overtaken(MemoryStore):
    """Another process saves its limits and first claim right after this one found none."""

    def __init__(self, *saved: str) -> None:
        super().__init__()
        self._saved: tuple[str, ...] | None = saved

    async def load(self, name: str) -> str | None:
        found = await super().load(name)
        if name == "policy" and self._saved is not None:
            saved, self._saved = self._saved, None
            other = MemoryStore()
            await Claims(other, SCOPE, "graph", DescriptionPolicy()).take(
                "G1", "one", 9e9, lambda: None
            )
            for key, text in other._texts.items():
                if any(part in key for part in saved):
                    await self.create(key, text)
        return found


async def test_limits_saved_by_another_process_between_two_reads_are_used() -> None:
    claims = Claims(_Overtaken("policy", "claim"), SCOPE, "graph", DescriptionPolicy())

    taken = await claims.take("G2", "two", 9e9, lambda: None)

    assert taken is not None and taken[1]
    assert taken[0].place == 2


async def test_a_claim_whose_limits_are_really_missing_is_still_fatal() -> None:
    claims = Claims(_Overtaken("claim"), SCOPE, "graph", DescriptionPolicy())

    with pytest.raises(CheckpointIntegrityError):
        await claims.take("G2", "two", 9e9, lambda: None)
