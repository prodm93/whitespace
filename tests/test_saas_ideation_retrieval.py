"""SaaS ideation searches for every selected need once, whatever interrupts it."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import pytest
from _durable_fakes import FakeDurableContext
from _ideation_retrieval_fakes import ScriptedGraph, edge
from _saas_bucket_fakes import CuttingContext, FakeBucket, install_bucket
from _saas_helpers import FakePipeline, FakeStore, _profile, install_runtime
from botocore.exceptions import ReadTimeoutError

from whitespace.agents._ideation_evidence import fold, nothing_searched
from whitespace.agents._ideation_results import BriefResult
from whitespace.retrieval_errors import CheckpointIntegrityError, RetrievalOwnershipError
from whitespace.schemas.gap import UnmetNeed

_FOLDER = "stage-state/u1/job-1/retrieval/v1/ideation/0-0/"


class Run:
    """One job's ideation calls over a bucket and a scripted graph."""

    def __init__(self, bucket: FakeBucket, pipeline: FakePipeline) -> None:
        self.bucket = bucket
        self.stages = pipeline.ideation_stages

    @property
    def graph(self) -> ScriptedGraph:
        return self.stages.graph

    def ideate(
        self,
        context: FakeDurableContext,
        needs: list[UnmetNeed],
        call: str = "0-0",
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from _ideation_step import _handle_ideation

        titles = [n.title for n in needs]
        session = {
            "profile": _profile().model_dump(),
            "needs": [n.model_dump() for n in needs],
            "user_selected_titles": titles,
            "gap_run_id": "gap-7",
            **(extra or {}),
        }
        _handle_ideation(session, context, {"selected_titles": titles}, "job-1", False, call)
        return session

    def halves(self) -> list[str]:
        return [kind for kind, _ in self.stages.calls]

    def saved(self, part: str) -> list[str]:
        """The saved objects of the first call whose name starts with ``part``."""
        names = [k.rsplit("/", 1)[1] for k in self.bucket.objects if k.startswith(_FOLDER)]
        return sorted(name for name in names if name.startswith(part))

    def change(self, part: str, change: Callable[[dict[str, Any]], Any]) -> None:
        (key,) = [k for k in self.bucket.objects if k.startswith(_FOLDER) and f"/{part}" in k]
        value = json.loads(self.bucket.objects[key])
        change(value)
        self.bucket.objects[key] = json.dumps(value).encode()


@pytest.fixture()
def run(monkeypatch: Any, request: Any) -> Run:
    import _runtime

    pipeline, bucket = FakePipeline(), FakeBucket()
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    install_bucket(monkeypatch, bucket)
    _runtime.run(_runtime.open_run("u1"))
    return Run(bucket, pipeline)


def _needs(count: int) -> list[UnmetNeed]:
    return [
        UnmetNeed(title=f"need-{n:02d}.", description="", current_state="", why_unmet="")
        for n in range(count)
    ]


def _do(coroutine: Any) -> Any:
    import _runtime

    return _runtime.run(coroutine)


def _select(needs: list[UnmetNeed]) -> dict[str, Any]:
    from _ideation_retrieval_step import _ideation_select_action

    titles = [n.title for n in needs]
    session = {
        "profile": _profile().model_dump(),
        "needs": [n.model_dump() for n in needs],
        "user_selected_titles": titles,
    }
    args = {"selected_titles": titles}
    return dict(_do(_ideation_select_action("job-1", "0-0", session, args, False)))


async def _slice(before: dict[str, Any] | None = None, seconds: float = 200.0) -> dict[str, Any]:
    from _deadline import Deadline
    from _ideation_retrieval_step import _ideation_retrieve_action

    return dict(await _ideation_retrieve_action("job-1", "0-0", before, Deadline(seconds)))


def test_the_council_starts_from_evidence_for_every_confirmed_need(run: Run) -> None:
    run.graph.facts = {"need-01": [edge("a", "e1")]}
    context = FakeDurableContext()

    run.ideate(context, _needs(10))

    assert context.step_calls == [
        "ideation_select-0-0",
        "ideation_retrieve-0-0_1",
        "ideation_retrieve-0-0_2",
        "ideation_retrieve-0-0_3",
        "ideation_communities-0-0",
        "ideation_first-0-0",
        "ideation_finish-0-0",
    ]
    assert sorted(run.graph.queries) == [f"need-{n:02d}." for n in range(10)]
    assert run.graph.owners == {"u1"}
    (completed,) = run.stages.evidence
    assert [o.status for o in completed.evidence.outcomes] == ["empty", "hits"] + ["empty"] * 8


def test_a_job_with_six_results_saved_searches_only_for_the_other_four(run: Run) -> None:
    from _ideation_progress import load_progress_of

    needs = _needs(10)
    _select(needs)
    _do(_slice())
    progress = _do(load_progress_of("job-1", "0-0"))
    for index in (4, 5):
        brief = progress.input.plan.briefs[index].identity
        _do(progress.save_result(index, BriefResult(brief=brief, status="empty")))
    run.graph.queries.clear()

    run.ideate(FakeDurableContext(), needs)

    assert sorted(run.graph.queries) == [f"need-{n:02d}." for n in range(6, 10)]
    assert run.halves() == ["first", "finish"]
    assert run.stages.evidence[0].evidence.done


def test_a_later_result_saved_before_an_interruption_is_used(run: Run) -> None:
    needs = _needs(8)
    _select(needs)
    before = _do(_slice())

    async def lose_need_06(query: str) -> None:
        if "need-06" in query:
            raise RetrievalOwnershipError("stop")

    async def search_out_of_order() -> None:
        from _ideation_progress import load_progress_of

        progress = await load_progress_of("job-1", "0-0")
        result = BriefResult(brief=progress.input.plan.briefs[7].identity, status="failed")
        await progress.save_result(7, result)

    _do(search_out_of_order())
    run.graph.before = lose_need_06
    with pytest.raises(RetrievalOwnershipError):
        _do(_slice(before))
    assert run.saved("range") == ["range-0.json"]
    run.graph.before = None
    run.graph.queries.clear()

    after = _do(_slice(before))

    assert after == {"done": True, "saved": False, "next": 8, "range": 4}
    assert run.graph.queries == ["need-06."]


@pytest.mark.parametrize(
    "step", ["ideation_select-0-0", "ideation_retrieve-0-0_1", "ideation_first-0-0"]
)
def test_a_step_cut_after_its_writes_repeats_no_search_and_no_draft(run: Run, step: str) -> None:
    context = CuttingContext(run.bucket, cut={step})

    run.ideate(context, _needs(3))

    assert len(run.graph.queries) == 3
    assert run.halves() == ["first", "finish"]


def test_a_saved_first_half_without_its_journal_goes_straight_to_the_finish(run: Run) -> None:
    run.ideate(FakeDurableContext(), _needs(2))
    run.graph.queries.clear()
    run.stages.calls.clear()
    context = FakeDurableContext()

    run.ideate(context, _needs(2))

    assert context.step_calls == ["ideation_select-0-0", "ideation_finish-0-0"]
    assert run.graph.queries == []
    assert run.halves() == ["finish"]


def test_a_first_half_saved_by_another_attempt_ends_the_searches(run: Run) -> None:
    from _stage_state import save_stage

    _select(_needs(6))
    before = _do(_slice())
    _do(save_stage("job-1", "ideated", {"selected_needs": []}, call="0-0"))
    run.graph.queries.clear()

    after = _do(_slice(before))

    assert (after["done"], after["saved"]) == (True, True)
    assert run.graph.queries == []


def test_a_crash_in_the_second_half_repeats_nothing_before_it(run: Run, monkeypatch: Any) -> None:
    context = FakeDurableContext()
    finish = run.stages.finish

    async def crash(*_a: Any, **_kw: Any) -> Any:
        raise ConnectionError("down")

    monkeypatch.setattr(run.stages, "finish", crash)
    with pytest.raises(ConnectionError):
        run.ideate(context, _needs(2))
    monkeypatch.setattr(run.stages, "finish", finish)
    run.graph.queries.clear()

    run.ideate(FakeDurableContext(_journal=dict(context._journal)), _needs(2))

    assert run.graph.queries == []
    assert run.halves() == ["first", "finish"]


def test_two_calls_of_one_job_keep_their_own_input_and_progress(run: Run) -> None:
    context, needs = FakeDurableContext(), _needs(2)

    run.ideate(context, needs[:1], "0-0")
    run.ideate(context, needs[1:], "1-0")

    assert run.graph.queries == ["need-00.", "need-01."]
    parts = [key.partition("/ideation/")[2] for key in run.bucket.objects]
    folders = {part.split("/")[0] for part in parts if part}
    assert folders == {"0-0", "1-0"}


def test_two_writers_of_one_batch_agree_on_its_evidence(run: Run) -> None:
    _select(_needs(3))
    calls = iter(range(100))

    async def before(_query: str) -> None:
        if next(calls) % 2:
            raise TimeoutError

    run.graph.before = before

    async def both() -> list[Any]:
        return list(await asyncio.gather(_slice(), _slice()))

    first, second = _do(both())

    assert first == second == {"done": True, "saved": False, "next": 3, "range": 0}
    assert run.saved("range") == ["range-0.json"]
    assert len(run.saved("result")) == 3


def test_every_writer_gets_the_first_saved_result_and_batch(run: Run) -> None:
    from _ideation_progress import load_progress_of

    _select(_needs(1))

    async def write(status: str) -> tuple[Any, Any]:
        progress = await load_progress_of("job-1", "0-0")
        plan = progress.input.plan
        result = BriefResult(brief=plan.briefs[0].identity, status=status)  # type: ignore[arg-type]
        batch = fold(plan, nothing_searched(plan), result)
        return await progress.save_result(0, result), await progress.commit(0, batch)

    first, second = _do(write("failed")), _do(write("empty"))

    assert first == second
    assert first[0].status == "failed"


def test_a_write_whose_answer_was_lost_is_not_searched_for_again(
    run: Run, monkeypatch: Any
) -> None:
    put, lost = run.bucket.put_object, ["result-1.json"]

    def losing(**kw: Any) -> Any:
        answer = put(**kw)
        if lost and kw["Key"].endswith(lost[0]):
            lost.clear()
            raise ReadTimeoutError(endpoint_url="https://s3")
        return answer

    monkeypatch.setattr(run.bucket, "put_object", losing)
    with pytest.raises(ReadTimeoutError):
        run.ideate(FakeDurableContext(), _needs(2))

    run.ideate(FakeDurableContext(), _needs(2))

    assert run.graph.queries.count("need-01.") == 1
    assert run.halves() == ["first", "finish"]


def test_no_time_to_search_ends_the_job_without_a_council_or_an_empty_batch(
    run: Run, monkeypatch: Any
) -> None:
    import _budget

    monkeypatch.setattr(_budget, "grant", lambda _c, _f, cap=None: 30.0 if cap else 600.0)
    context = FakeDurableContext()

    with pytest.raises(_budget.NoProgressError):
        run.ideate(context, _needs(2))

    assert context.step_calls[1:] == ["ideation_retrieve-0-0_1", "ideation_retrieve-0-0_2"]
    assert run.graph.queries == [] and run.halves() == []
    assert run.saved("range") == []


def test_no_council_starts_before_every_selected_need_was_searched_for(
    run: Run, monkeypatch: Any
) -> None:
    async def never_ends(_query: str) -> None:
        while True:
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                continue

    run.graph.before = never_ends
    limits = {"brief_seconds": 0.1, "grace": 0.02, "dispatch_floor": 0.01}
    # Reads that do not end retire the kept pipeline, so each slice has a new one.
    monkeypatch.setattr(
        type(run.stages), "retrieval", property(lambda stages: stages.graph.retrieval(**limits))
    )

    run.ideate(FakeDurableContext(), _needs(8))

    assert sorted(run.graph.queries) == [need.title for need in _needs(8)]
    assert run.halves() == ["first", "finish"]


def test_a_slice_past_its_time_box_ends_the_job_and_keeps_its_results(
    run: Run, monkeypatch: Any
) -> None:
    import _budget
    import _ideation_progress

    commit = _ideation_progress.SavedProgress.commit

    async def slow(self: Any, start: int, evidence: Any) -> Any:
        await asyncio.sleep(5)
        return await commit(self, start, evidence)

    monkeypatch.setattr(_ideation_progress.SavedProgress, "commit", slow)
    monkeypatch.setattr(_budget, "grant", lambda _c, _f, cap=None: 36.5)
    within = _budget.within
    monkeypatch.setattr(_budget, "within", lambda work, _seconds: within(work, 0.5, grace=0.1))

    with pytest.raises(_budget.StageTimeoutError):
        run.ideate(FakeDurableContext(), _needs(2))

    assert len(run.saved("result")) == 2
    assert run.saved("range") == [] and run.halves() == []


def test_more_needs_than_the_slices_allow_are_refused_before_any_search(
    run: Run, monkeypatch: Any
) -> None:
    import _ideation_retrieval_step
    from _deadline import NoProgressError

    monkeypatch.setattr(_ideation_retrieval_step, "MAX_SLICES", 2)
    run.ideate(FakeDurableContext(), _needs(8))
    run.graph.queries.clear()
    context = FakeDurableContext()

    with pytest.raises(NoProgressError, match="9 searches; the limit is 8. Select fewer gaps"):
        run.ideate(context, _needs(9), "1-0")

    assert context.step_calls == ["ideation_select-1-0"]
    assert run.graph.queries == []


def test_needs_without_technical_text_are_covered_without_a_graph_call(run: Run) -> None:
    needs = [UnmetNeed(title="—", description="", current_state="", why_unmet="")]
    context = FakeDurableContext()

    run.ideate(context, needs)

    assert run.graph.queries == []
    assert context.step_calls[1:4] == [
        "ideation_retrieve-0-0_1",
        "ideation_communities-0-0",
        "ideation_first-0-0",
    ]
    assert run.saved("range") == ["range-0.json"]
    assert run.stages.evidence[0].plan.unusable == (1,)


@pytest.mark.parametrize("letter", ["x", "文", "👩"])
def test_saved_results_and_step_results_stay_within_their_sizes(run: Run, letter: str) -> None:
    facts = [
        edge(f"f{n}", *(f"e{n}-{i}" for i in range(4)), fact=letter * 2_000) for n in range(12)
    ]
    run.graph.facts = {"need": facts}
    needs = [n.model_copy(update={"description": letter * 9_000}) for n in _needs(5)]
    context = FakeDurableContext()

    run.ideate(context, needs)

    results = [body for key, body in run.bucket.objects.items() if "/result-" in key]
    assert len(results) == 5
    assert max(map(len, results)) <= 16 * 1024
    assert all(json.loads(body)["body"]["found"] == 12 for body in results)
    assert max(len(json.dumps(value)) for value in context._journal.values()) < 64_000


def _damage_evidence(value: dict[str, Any]) -> None:
    value["body"]["chain"] = "0" * 64


def _damage_owner(value: dict[str, Any]) -> None:
    value["owner"] = "u2"


def _damage_shape(value: dict[str, Any]) -> None:
    value["body"] = {"unknown": 1}


@pytest.mark.parametrize("damage", [_damage_evidence, _damage_owner, _damage_shape])
def test_damaged_progress_stops_the_job_before_the_council(
    run: Run, damage: Callable[[dict[str, Any]], None]
) -> None:
    needs = _needs(6)
    _select(needs)
    _do(_slice())
    run.change("range-0", damage)

    with pytest.raises(CheckpointIntegrityError):
        run.ideate(FakeDurableContext(), needs)

    assert run.halves() == []


def test_a_changed_input_or_a_lost_batch_stops_the_job(run: Run) -> None:
    from _deadline import Deadline
    from _ideation_step import _ideation_first_action

    _select(_needs(6))
    partial = _do(_slice())
    whole = _do(_slice(partial))

    for retrieved in ({**whole, "range": 2}, {**whole, "next": 5}):
        with pytest.raises(CheckpointIntegrityError):
            _do(_ideation_first_action("job-1", "0-0", retrieved, Deadline(600)))
    with pytest.raises(CheckpointIntegrityError):
        _do(_slice({**partial, "range": 3}))
    run.change("input", lambda value: value["input"]["needs"][0].update(title="other"))
    run.graph.queries.clear()
    with pytest.raises(CheckpointIntegrityError):
        _do(_slice())
    with pytest.raises(CheckpointIntegrityError):
        _do(_ideation_first_action("job-1", "0-0", whole, Deadline(600)))
    assert run.graph.queries == [] and run.halves() == []


def test_missing_input_artifacts_stop_the_selection(run: Run) -> None:
    context = FakeDurableContext()
    gone = {"needs": None, "needs_ref": "artifact-needs-gone.json"}

    with pytest.raises(Exception, match="artifact-needs-gone"):
        run.ideate(context, _needs(1), extra=gone)

    assert context.step_calls == ["ideation_select-0-0"]
    assert run.graph.queries == [] and run.halves() == []
