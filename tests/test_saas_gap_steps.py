"""The SaaS gap analysis as a row of saved steps, across as many invocations as it needs."""

from __future__ import annotations

from typing import Any

import pytest
from _durable_fakes import FakeClock, FakeDurableContext
from _saas_helpers import FakePipeline, FakeStore, _profile, install_runtime
from _saas_stage_fakes import FakeGapStages


@pytest.fixture()
def pipeline(monkeypatch: Any, request: Any) -> FakePipeline:
    import _gap_actions
    import _gap_step
    import _runtime

    fake = FakePipeline()
    install_runtime(monkeypatch, fake, FakeStore(), request)

    async def local(paths: list[str], _owner: str, **_kw: Any) -> list[str]:
        return [f"/tmp/{p.rsplit('/', 1)[1]}" for p in paths]

    monkeypatch.setattr(_gap_actions, "localise_paths", local)
    monkeypatch.setattr(_gap_step, "_convert_reservation", lambda *_a: None)
    monkeypatch.setattr(_gap_step, "_release_reservation", lambda *_a: None)
    _runtime.run(_runtime.open_run("u1"))
    return fake


def _session(**extra: Any) -> dict[str, Any]:
    return {
        "profile": _profile().model_dump(),
        "domain": "AI",
        "profile_paths": ["uploads/u1/cv.pdf"],
        "doc_paths": ["uploads/u1/paper.pdf"],
        **extra,
    }


def _gap(context: FakeDurableContext, session: dict[str, Any], mode: Any = "required") -> Any:
    from _gap_step import _handle_gap_analysis

    return _handle_gap_analysis(context, session, "job-1", "u1", False, mode)


_ORDER = [
    "gap_prepare",
    "gap_embed_history_1",
    "gap_search",
    "gap_embed_findings_1",
    "gap_dedup_1",
    "gap_ontology",
    "gap_build_0",
    "gap_build_1",
    "gap_build_2",
    "gap_cleanup",
    "gap_communities",
    "gap_identify",
    "gap_finish",
    "convert_reservation",
]


def test_three_items_make_these_steps_in_this_order(pipeline: FakePipeline) -> None:
    context = FakeDurableContext()
    session = _session()

    result = _gap(context, session)

    assert context.step_calls == _ORDER
    assert result == {
        "summary": "Gap analysis complete. 1 gaps found: Gap A",
        "ran": True,
        "reservation_done": True,
    }
    assert session["gap_run_id"] == "job-1"
    assert session["need_titles"] == ["Gap A"]
    assert session["needs_ref"] is not None


@pytest.mark.parametrize(
    ("missing", "text"),
    [
        ({"profile": None}, "Cannot run: no profile. Call extract_profile first."),
        ({"domain": ""}, "Cannot run: no domain. Call stage(domain=...) first."),
    ],
)
def test_missing_input_blocks_in_prepare_and_no_other_gap_step_runs(
    pipeline: FakePipeline, missing: dict[str, Any], text: str
) -> None:
    context = FakeDurableContext()
    session = _session(**missing)

    result = _gap(context, session)

    assert context.step_calls == ["gap_prepare", "release_reservation_blocked"]
    assert (result["summary"], session["blocked_reason"]) == (text, text)


def test_another_users_key_is_refused_before_any_download(
    pipeline: FakePipeline, monkeypatch: Any
) -> None:
    import _gap_actions
    from _uploads import UploadPathError, localise_paths

    monkeypatch.setattr(_gap_actions, "localise_paths", localise_paths)

    with pytest.raises(UploadPathError):
        _gap(FakeDurableContext(), _session(doc_paths=["uploads/u2/theirs.pdf"]))

    assert pipeline.gap_stages.calls == []


@pytest.mark.protects("saas-gap-analysis-finishes-past-one-invocation")
@pytest.mark.protects("no-saas-step-runs-into-the-end-of-its-invocation")
def test_a_run_longer_than_one_invocation_hands_over_and_gives_the_same_result(
    pipeline: FakePipeline,
) -> None:
    from _budget import RESERVE_SECONDS, SLICE_FLOOR_SECONDS, UNIT_SECONDS

    still = FakeDurableContext(clock=FakeClock())
    still_session = _session()
    expected = _gap(still, still_session)
    pipeline.gap_stages = FakeGapStages(clock=FakeClock(), seconds_per_call=250)
    clock = pipeline.gap_stages.clock
    moving = FakeDurableContext(clock=clock)
    session = _session()

    result = _gap(moving, session)

    assert (result, session["need_titles"], session["needs_ref"]) == (
        expected,
        still_session["need_titles"],
        still_session["needs_ref"],
    )
    assert any(name.endswith("_handover1") for name, _ in moving.waits)
    assert clock is not None and clock.invocations > 1
    for name, left in moving.started_with.items():
        if not name.startswith("gap_") or (moving._journal.get(name) or {}).get("handover"):
            continue
        floor = (
            SLICE_FLOOR_SECONDS
            if name.startswith(("gap_embed", "gap_dedup", "gap_communities"))
            else UNIT_SECONDS
        )
        assert left - RESERVE_SECONDS >= floor, name


def test_a_cut_bulk_group_is_followed_by_one_step_for_each_item(
    pipeline: FakePipeline,
) -> None:
    from _budget import RESERVE_SECONDS, UNIT_SECONDS

    clock = FakeClock()
    pipeline.gap_stages = FakeGapStages(
        items=5, group=5, pending={0: [0, 1, 2, 3, 4]}, clock=clock, build_seconds=500
    )
    context = FakeDurableContext(clock=clock)

    _gap(context, _session())

    singles = [f"gap_build_{i}_single" for i in range(5)]
    built = [name for name in context.step_calls if name.startswith("gap_build_")]
    assert [n for n in built if "_again" not in n] == ["gap_build_0", *singles]
    for name in context.started_with:
        if name.startswith("gap_build_") and not context._journal[name].get("handover"):
            assert context.started_with[name] - RESERVE_SECONDS >= UNIT_SECONDS
    assert sum(1 for name, _ in context.waits if "gap_build_" in name) >= 4
    assert context.step_calls.index("gap_cleanup") > context.step_calls.index(singles[-1])


def test_more_than_8000_items_fail_the_job(pipeline: FakePipeline) -> None:
    from _gap_actions import TooManyItemsError

    pipeline.gap_stages = FakeGapStages(items=8001)

    with pytest.raises(TooManyItemsError, match="8001 documents and findings"):
        _gap(FakeDurableContext(), _session())


def test_with_no_reservation_the_reservation_steps_do_not_run(pipeline: FakePipeline) -> None:
    context = FakeDurableContext()

    result = _gap(context, _session(), mode="not_required")

    assert context.step_calls == _ORDER[:-1]
    assert result["reservation_done"] is False


@pytest.mark.parametrize(
    ("failing", "history", "findings"), [("h1", False, True), ("f1", True, False), ("", True, True)]
)
def test_a_failed_embedding_phase_turns_off_the_stages_that_need_its_vectors(
    pipeline: FakePipeline, failing: str, history: bool, findings: bool
) -> None:
    pipeline.gap_stages = FakeGapStages(embed_fails={failing})

    _gap(FakeDurableContext(), _session())

    assert pipeline.gap_stages.misses == [
        ("search", history),
        ("dedup", findings),
        ("identify", history),
    ]
