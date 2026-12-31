"""SaaS ideation is saved step by step: selection, searches, first half and second half."""

from __future__ import annotations

from typing import Any

import pytest
from _durable_fakes import FakeDurableContext
from _saas_helpers import FakePipeline, FakeStore, _need, _profile, install_runtime


@pytest.fixture()
def pipeline(monkeypatch: Any, request: Any) -> FakePipeline:
    import _runtime

    fake = FakePipeline()
    install_runtime(monkeypatch, fake, FakeStore(), request)
    _runtime.run(_runtime.open_run("u1"))
    return fake


def _session(**extra: Any) -> dict[str, Any]:
    return {
        "profile": _profile().model_dump(),
        "needs": [_need("Gap A").model_dump(), _need("Gap B").model_dump()],
        "user_selected_titles": ["Gap A"],
        "gap_run_id": "gap-7",
        **extra,
    }


def _ideate(
    context: FakeDurableContext,
    session: dict[str, Any],
    titles: tuple[str, ...] = ("Gap A",),
    call: str = "0-0",
) -> str:
    from _ideation_step import _handle_ideation

    args = {"selected_titles": list(titles)}
    return _handle_ideation(session, context, args, "job-1", False, call)


def test_ideation_runs_its_steps_in_order_with_todays_result(pipeline: FakePipeline) -> None:
    context = FakeDurableContext()
    session = _session()

    summary = _ideate(context, session)

    assert context.step_calls == [
        "ideation_select-0-0",
        "ideation_retrieve-0-0_1",
        "ideation_communities-0-0",
        "ideation_first-0-0",
        "ideation_finish-0-0",
    ]
    assert summary == "Ideation complete. 1 proposals: Idea X"
    assert session["proposal_titles"] == ["Idea X"]
    assert len(session["proposals_refs"]) == 1
    assert session["blocked_reason"] is None
    assert pipeline.ideation_stages.calls == [
        ("first", ["Gap A"]),
        ("finish", ("job-1-ideation-0-0", "gap-7", ["Gap A"])),
    ]
    assert pipeline.ideation_stages.jobs == ["job-1"]


@pytest.mark.parametrize(
    ("extra", "text", "blocked"),
    [
        ({"user_selected_titles": []}, "No sidecar was provided.", False),
        ({"profile": None}, "Cannot run: no profile.", True),
        ({"needs": []}, "Cannot run: no gap results yet. Run gap analysis first.", True),
    ],
)
def test_a_refusal_ends_in_the_selection_with_todays_text(
    pipeline: FakePipeline, extra: dict[str, Any], text: str, blocked: bool
) -> None:
    context = FakeDurableContext()
    session = _session(**extra)

    summary = _ideate(context, session)

    assert context.step_calls == ["ideation_select-0-0"]
    assert summary.endswith(text)
    assert (session.get("blocked_reason") == summary) is blocked
    assert pipeline.ideation_stages.calls == []


@pytest.mark.protects("saas-ideation-two-saved-steps")
def test_a_context_that_holds_the_first_step_runs_only_the_second(
    pipeline: FakePipeline,
) -> None:
    first = FakeDurableContext()
    _ideate(first, _session())
    saved = first._journal["ideation_first-0-0"]
    replay = FakeDurableContext(_journal={"ideation_first-0-0": saved})
    pipeline.ideation_stages.calls.clear()

    _ideate(replay, _session())

    assert [kind for kind, _ in pipeline.ideation_stages.calls] == ["finish"]


def test_a_first_half_past_its_time_box_fails_the_job(
    pipeline: FakePipeline, monkeypatch: Any
) -> None:
    import _budget

    pipeline.ideation_stages.first_delay = 5.0
    monkeypatch.setattr(_budget, "grant", lambda _c, _f, cap=None: cap or 0.05)
    context = FakeDurableContext()

    with pytest.raises(_budget.StageTimeoutError):
        _ideate(context, _session())

    assert context.step_calls[-1] == "ideation_first-0-0"
    assert pipeline.ideation_stages.finished == 0


def test_two_ideation_calls_in_one_job_keep_both_runs_and_each_replays(
    pipeline: FakePipeline,
) -> None:
    context = FakeDurableContext()
    session = _session(user_selected_titles=["Gap A", "Gap B"])

    _ideate(context, session, ("Gap A",), "0-0")
    _ideate(context, session, ("Gap B",), "1-0")

    finished = [args for kind, args in pipeline.ideation_stages.calls if kind == "finish"]
    assert finished == [
        ("job-1-ideation-0-0", "gap-7", ["Gap A"]),
        ("job-1-ideation-1-0", "gap-7", ["Gap B"]),
    ]
    replay = FakeDurableContext(_journal=dict(context._journal))
    pipeline.ideation_stages.calls.clear()
    _ideate(replay, session, ("Gap A",), "0-0")
    _ideate(replay, session, ("Gap B",), "1-0")
    assert pipeline.ideation_stages.calls == []
