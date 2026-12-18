"""A job's published result holds the proposals of every ideation call it made."""

from __future__ import annotations

from typing import Any

import pytest
from _durable_fakes import FakeDurableContext
from _saas_helpers import FakePipeline, FakeStore, _need, _profile, install_runtime
from _saas_stage_fakes import FakeIdeationStages


@pytest.fixture()
def pipeline(monkeypatch: Any, request: Any) -> FakePipeline:
    import _runtime

    fake = FakePipeline()
    install_runtime(monkeypatch, fake, FakeStore(), request)
    _runtime.run(_runtime.open_run("u1"))
    fake.ideation_stages = FakeIdeationStages(
        proposals_for={"Gap A": ["Idea A"], "Gap B": ["Idea B"], "Gap C": []}
    )
    return fake


def _session() -> dict[str, Any]:
    titles = ["Gap A", "Gap B", "Gap C"]
    return {
        "profile": _profile().model_dump(),
        "needs": [_need(t).model_dump() for t in titles],
        "user_selected_titles": titles,
        "gap_run_id": "gap-7",
        "proposals": [],
        "blocked_reason": None,
    }


def _job(context: FakeDurableContext, calls: list[tuple[str, str]]) -> dict[str, Any]:
    from _artifacts import publish_and_bound
    from _ideation_step import _handle_ideation
    from _loop import _compute_final_result

    session = _session()
    for title, call in calls:
        _handle_ideation(session, context, {"selected_titles": [title]}, "job-1", False, call)
    published: list[dict[str, Any]] = []
    publish_and_bound(
        "job-1",
        "u1",
        session,
        _compute_final_result(session),
        lambda _jid, res: published.append(res),
    )
    return published[0]


@pytest.mark.parametrize(
    ("calls", "titles"),
    [
        ([("Gap A", "0-0"), ("Gap B", "0-1")], ["Idea A", "Idea B"]),
        ([("Gap A", "0-0"), ("Gap B", "1-0")], ["Idea A", "Idea B"]),
        ([("Gap A", "0-0"), ("Gap C", "1-0")], ["Idea A"]),
    ],
)
def test_every_call_adds_its_proposals_and_a_replay_publishes_the_same(
    pipeline: FakePipeline, calls: list[tuple[str, str]], titles: list[str]
) -> None:
    context = FakeDurableContext()

    result = _job(context, calls)
    replayed = _job(FakeDurableContext(_journal=dict(context._journal)), calls)

    assert [p["title"] for p in result["proposals"]] == titles
    assert result["status"] == "done"
    assert replayed == result
