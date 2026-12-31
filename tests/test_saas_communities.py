"""Cleaning, grouping and exploring as durable steps, on write-once objects."""

from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _community_fakes import SCOPE, Explainer, answer, handles, pairs_index
from _durable_fakes import FakeDurableContext
from _gap_traversal_helpers import ROLES, CouncilModels, Traversal, say, traversal, use
from _saas_helpers import FakePipeline, FakeStore, _profile, install_runtime
from _saas_stage_fakes import FakeBucket, install_bucket
from botocore.exceptions import ClientError

from whitespace.agents._community_claims import DescriptionPolicy, Outcome
from whitespace.agents._community_descriptions import CommunityDescriptions
from whitespace.models.dispatch_guard import DispatchGuard
from whitespace.orchestration._gap_council_state import dump_mid_state
from whitespace.orchestration._gap_stages import GapStages
from whitespace.retrieval_errors import (
    CheckpointIntegrityError,
    CheckpointStorageError,
    RetrievalOwnershipError,
)

_FOLDER = "stage-state/u1/job-1/retrieval/v1/gap/gap/communities/"


@dataclass
class FlakyBucket(FakeBucket):
    """Fails once on the first put of an object whose name starts with ``fails``.

    With ``stored`` the object is kept and only the acknowledgement is lost.
    """

    fails: str = ""
    stored: bool = False

    def put_object(self, *, Key: str, **values: Any) -> dict[str, Any]:  # noqa: N803
        name = Key.removeprefix(_FOLDER)
        if not self.fails or not name.startswith(self.fails) or Key in self.objects:
            return super().put_object(Key=Key, **values)
        self.fails = ""
        if self.stored:
            super().put_object(Key=Key, **values)
        raise ClientError({"Error": {"Code": "InternalError", "Message": "secret"}}, "PutObject")

    def saved(self, name: str) -> dict[str, Any]:
        return json.loads(json.loads(self.objects[f"{_FOLDER}{name}.json"]))

    def replace(self, name: str, **values: Any) -> None:
        changed = {**self.saved(name), **values}
        self.objects[f"{_FOLDER}{name}.json"] = json.dumps(json.dumps(changed)).encode()


@dataclass
class Job:
    """The three steps between the graph build and the critic, each run on its own."""

    run: Traversal
    bucket: FlakyBucket
    name: str = "job-1"

    def do(self, work: Any) -> Any:
        import _runtime

        return _runtime.run(work)

    async def clean(self) -> Any:
        from _gap_identify_actions import _gap_cleanup_action

        return await _gap_cleanup_action(self.name, _deadline())

    async def group(self, seconds: float = 120) -> Any:
        from _gap_identify_actions import _gap_communities_action

        return await _gap_communities_action(self.name, _deadline(seconds))

    async def identify(self) -> Any:
        from _gap_identify_actions import _gap_identify_action
        from _stage_state import load_stage

        await _gap_identify_action(self.name, [], True, _deadline(600))
        return await load_stage(self.name, "identified")


def _deadline(seconds: float = 600) -> Any:
    from _budget import Deadline

    return Deadline(seconds)


def _look(_role: str, number: int, last: str) -> Any:
    """Search the groups, then ask for an explanation of the first one."""
    if number == 1:
        return use(("search_communities", {"query": "heat"}))
    found = handles(last, "community")
    if number == 2 and found:
        return use(("describe_community", {"community": found[0]}))
    return say("Done.")


@pytest.fixture
def job(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Job:
    import _runtime
    from _stage_state import save_stage

    run = traversal(CouncilModels(turn=_look))
    run.research.clean_run_duplicates = AsyncMock()
    pipeline = FakePipeline()
    dedup = SimpleNamespace(cached=lambda *_a, **_kw: nullcontext())
    pipeline.gap_stages = GapStages(run.council, None, dedup)  # type: ignore[assignment, arg-type]
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    bucket = FlakyBucket()
    install_bucket(monkeypatch, bucket)
    _runtime.run(_runtime.open_run("u1"))
    built: Any = {**run.initial, "doc_paths": ["a.pdf"], "findings": [], "findings_text": "x"}
    for name in ("job-1", "job-2"):
        _runtime.run(save_stage(name, "ontology", dump_mid_state({**built, "run_id": name})))
    return Job(run, bucket)


def _statuses(identified: dict[str, Any]) -> set[str]:
    return {entry["actions"][0]["status"] for entry in identified["evidence_by_role"].values()}


def test_the_steps_clean_once_group_once_and_explore_the_saved_groups(job: Job) -> None:
    assert job.do(job.clean()) == {"saved": False}
    assert job.do(job.group()) == {"grouped": True}
    identified = job.do(job.identify())

    job.run.research.clean_run_duplicates.assert_awaited_once_with("job-1", 1)
    assert len(job.run.explorer.prepared) == 1
    assert _statuses(identified) == {"ok"}
    assert job.do(job.clean()) == {"saved": True}
    assert job.do(job.group()) == {}
    assert len(job.run.explorer.prepared) == 1


def test_a_replay_with_saved_candidates_does_no_work_between_build_and_finish(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    import _gap_actions
    import _gap_step
    import _runtime
    from _stage_state import save_stage

    pipeline = FakePipeline()
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    install_bucket(monkeypatch, FakeBucket())
    monkeypatch.setattr(_gap_actions, "localise_paths", AsyncMock(return_value=[]))
    _runtime.run(_runtime.open_run("u1"))
    _runtime.run(save_stage("job-1", "identified", {"_identify_vector_name": None}))
    context = FakeDurableContext()
    session = {"profile": _profile().model_dump(), "domain": "AI", "doc_paths": []}

    _gap_step._handle_gap_analysis(context, session, "job-1", "u1", False, None)

    assert context.step_calls[-3:] == ["gap_cleanup", "gap_identify", "gap_finish"]
    assert not {"clean", "identify"} & {name for name, _ in pipeline.gap_stages.calls}


@pytest.mark.parametrize("after", [False, True])
def test_an_interrupted_cleanup_runs_again(job: Job, after: bool) -> None:
    clean = job.run.research.clean_run_duplicates
    if after:
        job.bucket.fails = "stage-state/u1/job-1/stage-cleaned"
    else:
        clean.side_effect = [ConnectionError("graph"), None]

    with pytest.raises((ConnectionError, ClientError)):
        job.do(job.clean())
    assert job.do(job.clean()) == {"saved": False}
    assert job.do(job.clean()) == {"saved": False}

    assert clean.await_count == 2


@pytest.mark.parametrize("stored", [False, True])
@pytest.mark.parametrize("name", ["expiry", "input", "output-", "grouping", "manifest"])
def test_a_grouping_cut_at_any_write_is_completed_by_the_next_attempt(
    job: Job, name: str, stored: bool
) -> None:
    job.bucket.fails, job.bucket.stored = name, stored

    with pytest.raises(CheckpointStorageError) as failed:
        job.do(job.group())
    assert "secret" not in str(failed.value)
    assert job.do(job.group()) == {"grouped": True}

    assert _statuses(job.do(job.identify())) == {"ok"}


def test_a_retry_after_the_first_attempts_expiry_reports_no_groups(job: Job) -> None:
    job.bucket.fails = "input"
    with pytest.raises(CheckpointStorageError):
        job.do(job.group())
    job.bucket.replace("expiry", expires=0)

    assert job.do(job.group()) == {"grouped": False}
    assert job.bucket.saved("manifest")["unavailable"] == "deadline"
    assert _statuses(job.do(job.identify())) == {"unavailable"}


def test_a_step_without_time_for_a_save_starts_no_grouping(job: Job) -> None:
    assert job.do(job.group(seconds=35)) == {"grouped": False}
    assert f"{_FOLDER}input.json" not in job.bucket.objects


def test_two_jobs_at_once_have_their_own_groups(job: Job) -> None:
    other = Job(job.run, job.bucket, "job-2")

    async def both() -> None:
        await asyncio.gather(job.group(), other.group())

    job.do(both())

    names = [key.split("/")[2] for key in job.bucket.objects if key.endswith("manifest.json")]
    assert sorted(names) == ["job-1", "job-2"]


def test_exploring_without_saved_groups_is_an_error(job: Job) -> None:
    with pytest.raises(CheckpointIntegrityError):
        job.do(job.identify())


@pytest.mark.parametrize("body", [b"{", b'{"a": 1}', b'"{}"'])
def test_a_damaged_object_is_an_error(job: Job, body: bytes) -> None:
    job.do(job.group())
    job.bucket.objects[f"{_FOLDER}manifest.json"] = body

    with pytest.raises(CheckpointIntegrityError):
        job.do(job.identify())


def test_a_storage_failure_during_exploration_stops_the_step(job: Job) -> None:
    job.do(job.group())
    job.bucket.fails = "descriptions/"

    with pytest.raises(CheckpointStorageError):
        job.do(job.identify())
    assert "stage-state/u1/job-1/stage-identified.json" not in job.bucket.objects


def test_the_members_share_a_fifth_of_the_time_left_for_work(job: Job) -> None:
    from _community_step import saved_exploration

    async def remaining() -> list[float]:
        exploration = await saved_exploration(
            job.run.explorer, "job-1", "gap", "gap", _deadline(130)
        )
        async with exploration.sessions(["G1", "G2"]) as sessions:
            return [session.guard.remaining() for session in sessions.values()]

    job.do(job.group())
    assert job.do(remaining()) == pytest.approx([20, 20], abs=1.5)


def test_a_store_for_another_owner_is_refused(job: Job) -> None:
    from _community_step import BucketStore

    with pytest.raises(RetrievalOwnershipError):
        BucketStore(SCOPE.model_copy(update={"owner": "u2"}))


# Explanations asked for by two steps of the same call, which see only each other's objects.


class Clock:
    now = 1_000.0

    def __call__(self) -> float:
        return self.now


def _service(
    model: Explainer, clock: Clock, policy: DescriptionPolicy | None = None
) -> CommunityDescriptions:
    from _community_step import BucketStore

    return CommunityDescriptions(
        model,  # type: ignore[arg-type]
        pairs_index(3),
        BucketStore(SCOPE),
        SCOPE,
        policy or DescriptionPolicy(),
        clock=clock,
    )


async def _ask(service: CommunityDescriptions, role: str, place: int) -> Outcome:
    community = pairs_index(3).get(sorted(c.id for c in _communities())[place])
    assert community is not None
    clock = asyncio.get_running_loop().time
    return await service.describe(role, community, DispatchGuard(clock() + 30, clock=clock))


def _communities() -> list[Any]:
    index = pairs_index(3)
    return [match.community for match in index.search("Alpha", [], limit=3)]


def test_two_steps_that_want_the_same_explanation_make_one_request(job: Job) -> None:
    model, clock = Explainer(), Clock()

    async def race() -> list[Outcome]:
        first, second = _service(model, clock), _service(model, clock)
        return await asyncio.gather(_ask(first, "G1", 0), _ask(second, "G2", 0))

    outcomes = job.do(race())

    assert len(model.requests) == 1
    assert outcomes[0] == outcomes[1] and outcomes[0].status == "described"


def test_two_steps_cannot_both_have_the_last_place(job: Job) -> None:
    model, clock, policy = Explainer(), Clock(), DescriptionPolicy(limit=1, per_role=1)

    async def race() -> list[Outcome]:
        first, second = _service(model, clock, policy), _service(model, clock, policy)
        return await asyncio.gather(_ask(first, "G1", 0), _ask(second, "G2", 1))

    assert sorted(o.status for o in job.do(race())) == ["budget_exhausted", "described"]
    assert len(model.requests) == 1


def test_a_claim_whose_acknowledgement_was_lost_is_never_requested(job: Job) -> None:
    model, clock = Explainer(), Clock()
    job.bucket.fails, job.bucket.stored = "descriptions/", True

    with pytest.raises(CheckpointStorageError):
        job.do(_ask(_service(model, clock), "G1", 0))
    clock.now += 60
    outcome = job.do(_ask(_service(model, clock), "G1", 0))

    assert outcome.status == "deadline"
    assert model.requests == []


def test_a_saved_explanation_outlives_its_claim_and_a_foreign_one_is_refused(job: Job) -> None:
    model, clock = Explainer(lambda _text: answer("Heat path")), Clock()
    first = job.do(_ask(_service(model, clock), "G1", 0))
    clock.now += 600

    assert job.do(_ask(_service(model, clock), "G2", 0)) == first
    assert len(model.requests) == 1

    result = next(key for key in job.bucket.objects if key.endswith("result.json"))
    name = result.removeprefix(_FOLDER).removesuffix(".json")
    job.bucket.replace(name, claim="another")
    with pytest.raises(CheckpointIntegrityError):
        job.do(_ask(_service(model, clock), "G3", 0))


def test_every_member_is_named_in_the_saved_candidates(job: Job) -> None:
    job.do(job.group())

    identified = job.do(job.identify())

    assert set(identified["evidence_by_role"]) == set(ROLES)
    assert [c["source_role"] for c in identified["candidates"]] == list(ROLES)
