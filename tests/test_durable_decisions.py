"""Replay compact router decisions without losing the user's exact gap selection."""

from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock

import pytest
from _journal import _assert_steps_bounded
from _saas_helpers import (
    _DONE,
    FakeDurableContext,
    FakePipeline,
    FakeRouter,
    FakeStore,
    _evt,
    _need,
    _profile,
    _tc,
    install_runtime,
)

from whitespace.store.base import GapRun


@pytest.mark.parametrize("count", [1, 9, 14])
@pytest.mark.parametrize("subset", [False, True])
def test_long_title_replay(
    monkeypatch: pytest.MonkeyPatch, request: Any, count: int, subset: bool
) -> None:
    import handler

    titles = ["課" * 5000 + str(i) for i in range(count)]
    prior = GapRun(
        run_id="r",
        timestamp=datetime.now(UTC),
        profile=_profile(),
        needs=[_need(t) for t in [*titles, "other"]],
    )
    pipeline = FakePipeline()
    pipeline.ideation_stages.proposals_for = {t: ["Idea " + t] for t in titles}
    expected = titles[::2] if subset else titles
    requested = [f"gap-{i + 1}" for i in range(0, count, 2)] if subset else titles
    turn = _tc("run_ideation", {"selected_titles": [*requested, "other", "課" * 5000, "gap-999"]})
    if subset:
        turn["content"] = "🚀" * 90000
        turn["tool_calls"].extend(
            {"id": str(i), "name": "get_status", "arguments": {"junk": "課" * 5000}}
            for i in range(20)
        )

    class Router(FakeRouter):
        async def call(self, **kwargs: Any) -> dict[str, Any]:
            if self._i == 1 and subset:
                status = kwargs["messages"][-1]["content"]
                assert titles[0] not in status
                assert all(alias in status for alias in requested)
            return await super().call(**kwargs)

    pipeline.router = Router([_tc("get_status"), turn, {**_DONE, "content": "課" * 90000}])
    install_runtime(monkeypatch, pipeline, FakeStore(gap_run=prior), request)
    monkeypatch.setattr(handler, "_validate_and_start", lambda *_: "not_required")
    published: list[Any] = []
    monkeypatch.setattr(handler, "_publish", lambda _, result: published.append(result))
    ctx = FakeDurableContext()
    event = _evt("job", "Ideate", user_id="u", selected_titles=titles)
    result = handler.handler(event, ctx)
    _assert_steps_bounded(ctx)
    assert result["status"] == "done"
    assert len(ctx._journal["decide-1"]["tool_calls"]) <= 11
    assert handler.handler(event, FakeDurableContext(_journal=ctx._journal.copy())) == result
    assert len(published) == 1
    assert [p["title"] for p in published[0]["proposals"]] == ["Idea " + t for t in expected]
    assert [args for name, args in pipeline.ideation_stages.calls if name == "first"] == [expected]
    assert pipeline.ideate_calls == 1


async def test_oversize_executable_argument_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    import _decisions

    pipeline = FakePipeline()
    pipeline.router = FakeRouter([_tc("stage", {"domain": "課" * 50000})])
    monkeypatch.setattr(_decisions, "get_pipeline", lambda: pipeline)
    result = await _decisions._decide([], [], 12)
    assert result["type"] == "stop" and "decision size" in result["blocked_reason"]
    assert "tool_calls" not in result


def test_identifier_never_shadows_a_confirmed_title() -> None:
    from _decisions import selection_ids

    assert selection_ids(["first", "gap-1", "first"]) == {"gap-2": "first", "gap-3": "gap-1"}


@pytest.mark.parametrize(
    "length,domain_size,retained",
    [(1025, 5, 1024), (1024, 31500, 0), (1024, 32500, 0), (1024, 5, 1024)],
)
async def test_decision_content_accounting(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    length: int,
    domain_size: int,
    retained: int,
) -> None:
    import _decisions

    pipeline = FakePipeline()
    call = _tc("stage", {"domain": "d" * domain_size})
    content = "private text".ljust(length, "x")
    pipeline.router = FakeRouter([{**call, "content": content}])
    monkeypatch.setattr(_decisions, "get_pipeline", lambda: pipeline)
    result = await _decisions._decide([], [], 12)
    assert result["content"] == content[:retained]
    assert "private text" not in caplog.text
    if retained < length:
        assert f"retained {retained} of {length} characters" in caplog.text
    else:
        assert "retained" not in caplog.text


def test_older_decision_cannot_dispatch_over_budget(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import handler

    pipeline = FakePipeline()
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    monkeypatch.setattr(handler, "_validate_and_start", lambda *_: "not_required")
    monkeypatch.setattr(handler, "_publish", lambda *_: None)
    dispatch = Mock(wraps=handler.dispatch_tool)
    monkeypatch.setattr(handler, "dispatch_tool", dispatch)
    calls = _tc("get_status")["tool_calls"] * 15
    ctx = FakeDurableContext(_journal={"decide-0": {"type": "tool_call", "tool_calls": calls}})
    handler.handler(_evt("job", "Analyse", user_id="u"), ctx)
    assert dispatch.call_count == 12
