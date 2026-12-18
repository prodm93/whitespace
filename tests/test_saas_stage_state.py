"""Each SaaS gap step reads only objects that no step changes, and writes only its own."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from _durable_fakes import FakeDurableContext
from _saas_helpers import FakePipeline, FakeStore, _profile, install_runtime
from _saas_stage_fakes import CuttingContext, FakeBucket, FakeGapStages, install_bucket


@pytest.fixture()
def world(monkeypatch: Any, request: Any) -> tuple[FakePipeline, FakeBucket]:
    import _gap_actions
    import _gap_step
    import _runtime

    fake = FakePipeline()
    fake.gap_stages = FakeGapStages(dedup_total=3)
    install_runtime(monkeypatch, fake, FakeStore(), request)
    bucket = FakeBucket()
    install_bucket(monkeypatch, bucket)

    async def local(paths: list[str], _owner: str, **_kw: Any) -> list[str]:
        return [f"/tmp/{p.rsplit('/', 1)[1]}" for p in paths]

    monkeypatch.setattr(_gap_actions, "localise_paths", local)
    monkeypatch.setattr(_gap_step, "_convert_reservation", lambda *_a: None)
    _runtime.run(_runtime.open_run("u1"))
    return fake, bucket


def _session() -> dict[str, Any]:
    return {"profile": _profile().model_dump(), "domain": "AI", "doc_paths": ["uploads/u1/a.pdf"]}


def _gap(context: Any) -> dict[str, Any]:
    from _gap_step import _handle_gap_analysis

    session = _session()
    _handle_gap_analysis(context, session, "job-1", "u1", False, "required")
    return session


def _deduped(bucket: FakeBucket) -> Any:
    (key,) = [k for k in bucket.objects if k.endswith("stage-deduped.json")]
    return json.loads(bucket.objects[key])


@pytest.mark.protects("a-repeated-step-after-its-write-gives-the-same-result")
def test_no_action_writes_an_object_that_it_read(world: tuple[FakePipeline, FakeBucket]) -> None:
    _, bucket = world
    context = CuttingContext(bucket)

    _gap(context)

    for name, ops in context.ops:
        read = {obj for op, obj in ops if op == "get"}
        wrote = {obj for op, obj in ops if op == "put"}
        assert read.isdisjoint(wrote), name
    assert not hasattr(bucket, "list_objects_v2") and not hasattr(bucket, "list_objects")


@pytest.mark.protects("a-repeated-step-after-its-write-gives-the-same-result")
@pytest.mark.parametrize("cut", ["gap_search", "gap_dedup_2", "gap_dedup_3"])
def test_a_step_cut_after_its_write_runs_again_on_the_same_input(
    world: tuple[FakePipeline, FakeBucket], monkeypatch: Any, request: Any, cut: str
) -> None:
    pipeline, bucket = world
    _gap(CuttingContext(bucket))
    expected = _deduped(bucket)
    again = FakeBucket()
    install_bucket(monkeypatch, again)
    pipeline.gap_stages = FakeGapStages(dedup_total=3)
    context = CuttingContext(again, cut={cut})

    _gap(context)

    first, second = context.of(cut)
    if cut in ("gap_search", "gap_dedup_3"):
        assert [o for o in second if o[0] == "put"] == []
    else:
        assert [o for o in first if o[0] == "get"] == [o for o in second if o[0] == "get"]
    assert _deduped(again) == expected


def test_a_slice_run_again_that_stops_elsewhere_writes_another_object(
    world: tuple[FakePipeline, FakeBucket],
) -> None:
    pipeline, bucket = world
    pipeline.gap_stages = FakeGapStages(dedup_total=3, dedup_steps=[2, 1, 1, 1])
    context = CuttingContext(bucket, cut={"gap_dedup_1"})

    _gap(context)

    first, second = context.of("gap_dedup_1")
    assert ("put", "dedup-0-2.json") in first
    assert ("put", "dedup-0-1.json") in second
    (following,) = context.of("gap_dedup_2")
    assert ("get", "dedup-0-1.json") in following
    assert ("get", "dedup-0-2.json") not in following


def test_the_cache_reads_exactly_the_saved_vector_names_in_order(
    world: tuple[FakePipeline, FakeBucket],
) -> None:
    _, bucket = world
    context = CuttingContext(bucket)

    _gap(context)

    (identify,) = context.of("gap_identify")
    reads = [obj for op, obj in identify if op == "get"]
    assert len(reads) == 3
    assert reads[0] == "stage-ontology.json"
    assert reads[1].startswith("vectors-history-0-2-") and reads[1].endswith(".json")
    assert reads[2].startswith("vectors-findings-0-1-") and reads[2].endswith(".json")


def test_a_slice_granted_100_seconds_gives_its_stage_at_most_70(
    world: tuple[FakePipeline, FakeBucket],
) -> None:
    import _runtime
    from _budget import Deadline
    from _gap_actions import _gap_embed_action, _gap_prepare_action

    pipeline, _ = world
    _runtime.run(_gap_prepare_action("job-1", _session(), False, Deadline(600)))

    _runtime.run(_gap_embed_action("job-1", "history", "prepared", None, Deadline(100)))

    (seconds,) = [value for kind, value in pipeline.gap_stages.calls if kind == "embed"]
    assert seconds <= 70


@pytest.mark.parametrize("unit", ["stage", "slice", "build"])
def test_a_slow_read_ends_the_step_at_its_time_box(
    world: tuple[FakePipeline, FakeBucket], unit: str
) -> None:
    import _runtime
    from _budget import Deadline, StageTimeoutError, run_unit
    from _gap_actions import (
        _gap_build_action,
        _gap_embed_action,
        _gap_prepare_action,
        _gap_search_action,
    )

    _, bucket = world
    _runtime.run(_gap_prepare_action("job-1", _session(), False, Deadline(600)))
    bucket.get_delay = 1.0
    actions = {
        "stage": lambda d: _gap_search_action("job-1", [], True, d),
        "slice": lambda d: _gap_embed_action("job-1", "history", "prepared", None, d),
        "build": lambda d: _gap_build_action("job-1", 0, 1, d),
    }
    context = FakeDurableContext()
    started = time.monotonic()

    with pytest.raises(StageTimeoutError):
        run_unit(context, unit, actions[unit], floor=0, cap=0.05)

    assert time.monotonic() - started < 0.9
    assert context.step_calls == [unit]
    bucket.get_delay = 0.0
