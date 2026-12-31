"""SaaS invocation reserve handovers, lazy bounded connection open, and stage recovery."""

from __future__ import annotations

import asyncio
import sys
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from _durable_fakes import FakeClock, FakeDurableContext
from _saas_helpers import (
    _DONE,
    FakePipeline,
    FakeRouter,
    FakeStore,
    _evt,
    _need,
    _profile,
    _tc,
    install_runtime,
)
from _saas_stage_fakes import FakeBucket, install_bucket


def test_handler_hands_over_when_one_second_remains_before_external_work(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import handler

    pipeline = FakePipeline()
    pipeline.router = FakeRouter([_tc("query_knowledge_graph", {"question": "q"}), _DONE])
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    boto3 = MagicMock()
    boto3.client.return_value.head_object.return_value = {"ContentLength": 10, "ETag": '"e"'}
    monkeypatch.setitem(sys.modules, "boto3", boto3)
    monkeypatch.setattr(handler, "_validate_and_start", lambda _jid, _uid: "not_required")
    monkeypatch.setattr(handler, "_publish", lambda _jid, _res: None)

    clock = FakeClock()
    clock.advance(899.0)
    ctx = FakeDurableContext(clock=clock)
    event = _evt("j1", "Ask", user_id="u1", doc_paths=["uploads/u1/a.pdf"])

    handler.handler(event, ctx)

    assert ctx.waits, "must hand over when only 1s remains"
    assert clock.invocations >= 2
    worked = [
        name
        for name, entry in ctx._journal.items()
        if not (isinstance(entry, dict) and entry.get("handover"))
    ]
    assert worked
    assert all(ctx.started_with[name] >= 120.0 for name in worked if name in ctx.started_with)
    assert ctx._journal["validate_and_start"].get("handover") is True


def test_replay_with_only_publish_remaining_does_not_open_run(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import handler

    pipeline = FakePipeline()
    pipeline.router = FakeRouter([_DONE])
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    monkeypatch.setitem(sys.modules, "boto3", MagicMock())
    monkeypatch.setattr(handler, "_validate_and_start", lambda _jid, _uid: "not_required")
    published: list[dict[str, Any]] = []
    monkeypatch.setattr(handler, "_publish", lambda _jid, res: published.append(res))

    first = FakeDurableContext()
    handler.handler(_evt("j1", "Done", user_id="u1"), first)
    journal = dict(first._journal)
    journal.pop("publish_results", None)

    async def broken_open(_uid: str) -> None:
        raise RuntimeError("neo4j unreachable on replay")

    monkeypatch.setattr(handler, "open_run", broken_open)
    published.clear()
    replay = FakeDurableContext(_journal=journal)

    result = handler.handler(_evt("j1", "Done", user_id="u1"), replay)

    assert result["status"] == "done"
    assert len(published) == 1


def test_initial_open_run_is_bounded_and_hands_over_on_timeout(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _budget
    import handler

    pipeline = FakePipeline()
    pipeline.router = FakeRouter([_DONE])
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    monkeypatch.setitem(sys.modules, "boto3", MagicMock())
    monkeypatch.setattr(handler, "_validate_and_start", lambda _jid, _uid: "not_required")
    monkeypatch.setattr(handler, "_publish", lambda _jid, _res: None)

    attempts = 0
    real_open = handler.open_run

    async def slow_first_open(uid: str) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            await asyncio.sleep(5.0)
        await real_open(uid)

    monkeypatch.setattr(handler, "open_run", slow_first_open)
    real_grant = _budget.grant
    monkeypatch.setattr(
        _budget,
        "grant",
        lambda ctx, floor, cap=None: 0.05 if attempts == 0 else real_grant(ctx, floor, cap),
    )

    clock = FakeClock()
    ctx = FakeDurableContext(clock=clock)
    result = handler.handler(_evt("j1", "Done", user_id="u1"), ctx)

    assert result["status"] == "done"
    assert attempts == 2
    assert ctx._journal["rehydrate_session"].get("handover") is True


def test_interrupted_search_recovers_saved_checkpoint_without_overwriting(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _gap_actions
    import _runtime
    from _budget import Deadline
    from _stage_state import load_stage, save_stage

    pipeline = FakePipeline()
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    install_bucket(monkeypatch, FakeBucket())
    _runtime.run(_runtime.open_run("u1"))
    _runtime.run(save_stage("job-1", "prepared", {"domain": "energy", "embed_texts": []}))

    responses = [
        {"domain": "energy", "new_findings": [{"title": "Finding new 1"}], "embed_texts": []},
        {"domain": "energy", "new_findings": [{"title": "Finding new 2"}], "embed_texts": []},
    ]
    pipeline.gap_stages.search = AsyncMock(side_effect=responses)  # type: ignore[method-assign]

    _runtime.run(_gap_actions._gap_search_action("job-1", [], True, Deadline(600)))
    _runtime.run(_gap_actions._gap_search_action("job-1", [], True, Deadline(600)))

    saved = _runtime.run(load_stage("job-1", "searched"))
    assert saved["new_findings"] == [{"title": "Finding new 1"}]
    assert pipeline.gap_stages.search.await_count == 1


def test_interrupted_ideation_first_recovers_saved_checkpoint_without_repeating(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _ideation_retrieval_step
    import _ideation_step
    import _runtime
    from _budget import Deadline
    from _stage_state import load_stage

    pipeline = FakePipeline()
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    install_bucket(monkeypatch, FakeBucket())
    _runtime.run(_runtime.open_run("u1"))

    outputs = [
        {"selected_needs": [{"title": "A"}], "v": 1},
        {"selected_needs": [{"title": "A"}], "v": 2},
    ]
    pipeline.ideation_stages.first = AsyncMock(side_effect=outputs)  # type: ignore[method-assign]
    session = {
        "profile": _profile().model_dump(),
        "needs": [_need("A").model_dump()],
        "user_selected_titles": ["A"],
    }
    args = {"selected_titles": ["A"]}

    async def attempt() -> None:
        selected = await _ideation_retrieval_step._ideation_select_action(
            "job-1", "0-0", session, args, False
        )
        if selected["saved"]:
            return
        retrieved = await _ideation_retrieval_step._ideation_retrieve_action(
            "job-1", "0-0", None, Deadline(600)
        )
        for _ in range(2):
            await _ideation_step._ideation_first_action("job-1", "0-0", retrieved, Deadline(600))

    _runtime.run(attempt())
    _runtime.run(attempt())

    saved = _runtime.run(load_stage("job-1", "ideated", call="0-0"))
    assert saved["v"] == 1
    assert pipeline.ideation_stages.first.await_count == 1
