"""An explanation of a group: only on request, once for the council, within its limits."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from _community_fakes import SCOPE, Explainer, answer, pairs_index

from whitespace.agents import _community_descriptions
from whitespace.agents._community_claims import DescriptionPolicy, Outcome
from whitespace.agents._community_descriptions import CommunityDescriptions
from whitespace.agents._community_store import MemoryStore
from whitespace.models import dispatch_guard
from whitespace.models.dispatch_guard import DispatchGuard
from whitespace.retrieval_errors import CheckpointIntegrityError
from whitespace.tools.graph._communities import Community, CommunityIndex


class Council:
    """One council run on a clock of its own; ``restart`` is a new process of the same run."""

    def __init__(self, index: CommunityIndex, model: Explainer, **limits: int) -> None:
        self.now = 1000.0
        self.index = index
        self.model = model
        self.store = MemoryStore()
        self.restart(**limits)

    def restart(self, **limits: int) -> None:
        self.service = CommunityDescriptions(
            self.model,  # type: ignore[arg-type]
            self.index,
            self.store,
            SCOPE,
            DescriptionPolicy(**limits),
            clock=lambda: self.now,
        )

    def group(self, number: int) -> Community:
        """The group of ``Alpha <number>`` and ``Beta <number>``."""
        for match in self.index.search(f"alpha {number}", [f"a{number:02}"], limit=99):
            if match.community.members[0].uuid == f"a{number:02}":
                return match.community
        raise AssertionError("no such group")

    async def ask(self, role: str, number: int, seconds: float = 60.0) -> Outcome:
        guard = DispatchGuard(self.now + seconds, clock=lambda: self.now)
        return await self.service.describe(role, self.group(number), guard)


async def test_a_first_request_gets_a_supported_explanation() -> None:
    council = Council(pairs_index(2), Explainer())

    outcome = await council.ask("G1", 1)

    assert outcome == Outcome(
        status="described", name="A cluster", summary="One limits the other.", facts=("link-01",)
    )
    (sent,) = council.model.requests
    assert '"Alpha 1" -> "Beta 1" (relation "RELATES"): "Alpha 1 limits Beta 1."' in sent
    assert "link-01" not in sent and "Alpha 0" not in sent


async def test_three_members_at_once_cause_one_request() -> None:
    council = Council(pairs_index(1), Explainer())

    outcomes = await asyncio.gather(*(council.ask(role, 0) for role in ("G1", "G2", "G3")))

    assert {outcome.status for outcome in outcomes} == {"described"}
    assert len(council.model.requests) == 1
    assert council.service.counts["reserved"] == 1
    assert council.service.counts["shared"] == 2


@pytest.mark.parametrize("leaver", [0, 1])
async def test_a_member_that_leaves_does_not_stop_the_others(leaver: int) -> None:
    go = asyncio.Event()

    async def reply() -> str:
        await go.wait()
        return answer()

    council = Council(pairs_index(1), Explainer(lambda _text: reply()))
    asked = [asyncio.create_task(council.ask(role, 0)) for role in ("G1", "G2", "G3")]
    while not council.model.requests:
        await asyncio.sleep(0)
    asked[leaver].cancel()
    await asyncio.sleep(0)
    go.set()

    results = await asyncio.gather(*asked, return_exceptions=True)

    assert isinstance(results.pop(leaver), asyncio.CancelledError)
    assert [r.status for r in results] == ["described"] * 2  # type: ignore[union-attr]


async def test_one_member_has_four_places_and_can_still_use_what_others_asked() -> None:
    council = Council(pairs_index(6), Explainer())
    for number in range(4):
        assert (await council.ask("G1", number)).status == "described"

    refused = await council.ask("G1", 4)
    colleague = await council.ask("G2", 4)
    reused = await council.ask("G1", 4)

    assert refused.status == "budget_exhausted"
    assert colleague.status == reused.status == "described"
    assert len(council.model.requests) == 5


async def test_the_council_has_twelve_places_that_a_restart_does_not_give_back() -> None:
    council = Council(pairs_index(13), Explainer())
    for number in range(12):
        assert (await council.ask(f"G{number // 4 + 1}", number)).status == "described"

    for _ in range(2):
        assert (await council.ask("G4", 12)).status == "budget_exhausted"
        assert (await council.ask("G4", 11)).status == "described"
        council.restart()

    assert len(council.model.requests) == 12


async def test_the_total_holds_where_a_member_has_places_left() -> None:
    council = Council(pairs_index(6), Explainer(), limit=5, per_role=4)
    for role, number in [("G1", 0), ("G1", 1), ("G1", 2), ("G2", 3), ("G2", 4)]:
        await council.ask(role, number)

    assert (await council.ask("G3", 5)).status == "budget_exhausted"


async def test_two_processes_race_for_the_last_place() -> None:
    council = Council(pairs_index(3), Explainer(), limit=2, per_role=2)
    await council.ask("G1", 0)
    first = council.service
    council.restart(limit=2, per_role=2)
    second = council.service
    guard = DispatchGuard(council.now + 60, clock=lambda: council.now)

    same = await asyncio.gather(
        first.describe("G1", council.group(1), guard),
        second.describe("G2", council.group(1), guard),
    )

    assert [outcome.status for outcome in same] == ["described"] * 2
    assert len(council.model.requests) == 2
    assert (await council.ask("G3", 2)).status == "budget_exhausted"


async def test_saved_limits_hold_after_the_settings_change() -> None:
    council = Council(pairs_index(4), Explainer(), limit=1, per_role=1)
    await council.ask("G1", 0)
    council.restart(limit=12, per_role=4)

    assert (await council.ask("G2", 1)).status == "budget_exhausted"


@pytest.mark.parametrize("limits", [{"limit": 0}, {"per_role": -1}, {"limit": 3}, {"limit": None}])
def test_limits_that_make_no_sense_are_refused(limits: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        DescriptionPolicy(**limits)


async def test_a_claim_without_its_limits_is_fatal() -> None:
    council = Council(pairs_index(2), Explainer())
    await council.ask("G1", 0)
    del council.store._texts["policy"]
    council.restart()

    with pytest.raises(CheckpointIntegrityError):
        await council.ask("G1", 1)


def _saved(council: Council, part: str) -> str:
    return next(name for name in council.store._texts if name.endswith(part))


async def test_an_abandoned_request_keeps_its_place_and_is_not_repeated() -> None:
    council = Council(pairs_index(2), Explainer(), limit=1, per_role=1)
    await council.ask("G1", 0)
    del council.store._texts[_saved(council, "/result")]
    council.restart()
    waiting = asyncio.create_task(council.ask("G2", 0))
    await asyncio.sleep(0.05)
    council.now += 11.0

    assert (await waiting).status == "deadline"
    assert (await council.ask("G2", 1)).status == "budget_exhausted"
    assert len(council.model.requests) == 1


async def test_a_saved_result_is_used_long_after_its_time() -> None:
    council = Council(pairs_index(1), Explainer())
    await council.ask("G1", 0)
    council.restart()
    council.now += 500.0

    assert (await council.ask("G2", 0)).status == "described"
    assert len(council.model.requests) == 1


async def test_an_answer_after_its_time_is_not_used() -> None:
    council = Council(pairs_index(1), Explainer())

    def late(_text: str) -> str:
        council.now += 10.5
        return answer()

    council.model._reply = late

    assert (await council.ask("G1", 0)).status == "deadline"
    assert '"status":"deadline"' in council.store._texts[_saved(council, "/result")]
    council.restart()
    assert (await council.ask("G2", 0)).status == "deadline"
    assert len(council.model.requests) == 1


async def test_a_saved_result_from_after_its_time_is_not_used() -> None:
    council = Council(pairs_index(1), Explainer())
    await council.ask("G1", 0)
    name = _saved(council, "/result")
    late = council.store._texts[name].replace('"completed":1000.0', '"completed":1010.5')
    assert late != council.store._texts[name]
    council.store._texts[name] = late
    council.restart()

    assert (await council.ask("G2", 0)).status == "deadline"


@pytest.mark.parametrize("part", ["/claim", "/result"])
async def test_a_result_or_claim_of_something_else_is_fatal(part: str) -> None:
    council = Council(pairs_index(2), Explainer())
    await council.ask("G1", 0)
    name = _saved(council, part)
    text = council.store._texts[name]
    if part == "/result":
        council.store._texts[name] = text.replace('"claim_id":"', '"claim_id":"x')
    else:
        council.store._texts[name] = text.replace('"place":1', '"place":2')
    council.restart()

    with pytest.raises(CheckpointIntegrityError):
        await council.ask("G2", 0)


@pytest.mark.parametrize(
    "reply",
    [
        "no json",
        "[]",
        answer(name=""),
        answer(name="n" * 101),
        answer(summary="s" * 401),
        answer(facts=[]),
        answer(facts=["F1", "F9"]),
        answer(facts=[1]),
        answer(facts=["link-00"]),
        '{"name": "n", "summary": "s"}',
        '{"name": "n", "summary": "s", "facts": ["F1"], "more": 1}',
        "",
    ],
)
async def test_an_answer_that_is_not_supported_is_refused_and_not_repeated(reply: str) -> None:
    council = Council(pairs_index(1), Explainer(lambda _text: reply))

    assert (await council.ask("G1", 0)).status == "invalid_response"
    assert (await council.ask("G2", 0)).status == "invalid_response"
    assert len(council.model.requests) == 1


async def test_an_answer_at_the_length_limits_is_used() -> None:
    council = Council(pairs_index(1), Explainer(lambda _t: answer("n" * 100, "s" * 400)))

    assert (await council.ask("G1", 0)).status == "described"


async def test_a_failed_model_leaves_the_plain_group() -> None:
    council = Council(pairs_index(1), Explainer(lambda _t: RuntimeError("All models failed")))

    assert (await council.ask("G1", 0)).status == "generation_failed"


async def test_a_model_that_does_not_answer_is_left_at_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_community_descriptions, "_SECONDS", 0.2)
    monkeypatch.setattr(dispatch_guard, "_LEAST_SECONDS", 0.05)
    council = Council(pairs_index(1), Explainer(lambda _text: asyncio.sleep(30)))
    loop = asyncio.get_running_loop()
    started = loop.time()

    outcome = await council.service.describe(
        "G1", council.group(0), DispatchGuard(loop.time() + 60)
    )

    assert outcome.status == "deadline"
    assert loop.time() - started < 5


async def test_too_little_time_starts_nothing_but_still_shares() -> None:
    council = Council(pairs_index(3), Explainer())
    await council.ask("G1", 0)

    assert (await council.ask("G1", 1, seconds=4.999)).status == "deadline"
    assert (await council.ask("G1", 0, seconds=4.999)).status == "described"
    assert council.service.counts["reserved"] == 1
    assert (await council.ask("G1", 2, seconds=5.0)).status == "described"
    assert len(council.model.requests) == 2


async def test_a_group_without_facts_takes_no_place() -> None:
    index = pairs_index(1, alone=1)
    council = Council(index, Explainer())
    lone = index.search("lone", [], limit=1)[0].community

    outcome = await council.service.describe("G1", lone, DispatchGuard(9e9))

    assert outcome.status == "no_evidence"
    assert council.store._texts == {} and council.model.requests == []


async def test_the_model_reads_at_most_three_thousand_characters() -> None:
    from _community_fakes import projected_link

    from whitespace.tools.graph._projection import ProjectedEntity, Projection

    names = [ProjectedEntity(uuid=f"e{n:03}", name=f"Entity {n} " + "x" * 200) for n in range(80)]
    links = [projected_link(f"l{n}", "e000", f"e{n:03}", "fact " * 400) for n in range(1, 80)]
    projection = Projection(owner="u1", as_of="t", entities=tuple(names), links=tuple(links))
    index = CommunityIndex(projection, [[e.uuid for e in names]], projection.fingerprint())
    council = Council(index, Explainer())
    community = index.search("entity", [], limit=1)[0].community

    outcome = await council.service.describe("G1", community, DispatchGuard(9e9))

    assert outcome.status == "described"
    assert 2_000 < len(council.model.requests[0]) <= 3_000


async def test_a_storage_failure_is_raised() -> None:
    class Broken(MemoryStore):
        async def create(self, name: str, text: str) -> bool:
            raise ConnectionError("storage is down")

    council = Council(pairs_index(1), Explainer())
    council.store = Broken()
    council.restart()

    with pytest.raises(ConnectionError):
        await council.ask("G1", 0)
    assert council.model.requests == []


async def test_the_end_of_the_council_stops_what_still_runs() -> None:
    stopped: list[bool] = []

    async def reply() -> str:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            stopped.append(True)
            raise
        return answer()

    council = Council(pairs_index(2), Explainer(lambda _text: reply()))
    asked = asyncio.create_task(council.ask("G1", 0))
    while not council.model.requests:
        await asyncio.sleep(0)
    await asyncio.sleep(0)

    await council.service.close()

    assert stopped == [True]
    assert (await asked).status == "deadline"
    assert (await council.ask("G2", 1)).status == "deadline"
    assert not [name for name in council.store._texts if name.endswith("/result")]
