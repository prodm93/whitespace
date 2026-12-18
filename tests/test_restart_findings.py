"""A restart uses the submitted retention choice even when the model stages again."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _completion_helpers import install_bounded_dynamo
from _enqueue_helpers import _auth_event, _fake_boto3, _patch, enqueue_handler
from _saas_helpers import (
    _DONE,
    FakeDurableContext,
    FakePipeline,
    FakeRouter,
    _need,
    _profile,
    _tc,
    install_runtime,
)

from whitespace.api.handlers import _run_orchestrator
from whitespace.api.models import OrchestrateRequest
from whitespace.api.routes.orchestrate import trigger_orchestration
from whitespace.api.state import app_state
from whitespace.orchestration._run_records import save_gap_result
from whitespace.store.sqlite_store import SqliteSessionStore


def _restart(keep: bool, override: bool = True) -> dict[str, Any]:
    return dict(
        intent="Restart",
        gap_run_id="saved",
        fresh_start=True,
        **({"keep_findings": keep} if override else {}),
        ask_questions=False,
    )


def _router(keep: bool, stage: str) -> FakeRouter:
    args: dict[str, Any] = {"domain": "solar"}
    if stage == "opposite":
        args["keep_findings"] = not keep
    steps = [] if stage == "direct" else [_tc("stage", args)]
    return FakeRouter([*steps, _tc("run_gap_analysis"), _DONE])


@pytest.mark.parametrize("keep", [True, False])
@pytest.mark.parametrize("stage", ["direct", "missing", "opposite"])
@pytest.mark.parametrize("same", [True, False])
@pytest.mark.parametrize("ask", [True, False])
@pytest.mark.parametrize("override", [False, True])
async def test_local_restart(
    tmp_path: Path, keep: bool, stage: str, same: bool, ask: bool, override: bool
) -> None:
    store = SqliteSessionStore(tmp_path / "db")
    app_state.set_store(store)
    await save_gap_result(
        store,
        "saved",
        "solar",
        [_need("Gap")],
        profile=_profile(),
        keep_findings=not keep if override else keep,
    )
    app_state.ingest_job_id = "latest"
    app_state.set_pending_ingest("other", ["cv.txt"], not keep)
    app_state.mark_ingest_consumed(app_state.ingest_generation(), "saved" if same else "empty")
    queue = SimpleNamespace(enqueue=AsyncMock(return_value="job"))
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(queue=queue)))
    await trigger_orchestration(
        OrchestrateRequest(**{**_restart(keep, override), "ask_questions": ask}),
        req,
        SimpleNamespace(user_id="u1"),
    )
    pipeline: Any = FakePipeline()
    pipeline.pending_questions = AsyncMock(return_value=None)
    pipeline.router = _router(keep, stage)
    analyse = AsyncMock(return_value=[_need("Gap")])
    if ask:
        pipeline.analyse_gaps_with_questions = analyse
    else:
        pipeline.analyse_gaps = analyse
    await _run_orchestrator("job", queue.enqueue.await_args.args[1], pipeline)
    call = analyse.await_args
    assert call.args[2] == (["cv.txt"] if same else [])
    assert call.kwargs["keep_findings"] is keep


@pytest.mark.parametrize("keep", [True, False])
@pytest.mark.parametrize("stage", ["direct", "missing", "opposite"])
@pytest.mark.parametrize("override", [False, True])
def test_queued_restart(
    monkeypatch: pytest.MonkeyPatch, request: Any, keep: bool, stage: str, override: bool
) -> None:
    import _gap_actions
    import handler

    with monkeypatch.context() as mp:
        aws = _fake_boto3()
        _patch(mp, aws)
        response = enqueue_handler.handler(
            _auth_event("u1", "free", _restart(keep, override)), None
        )
        assert response["statusCode"] == 200
        event = json.loads(aws.client.return_value.send_message.call_args.kwargs["MessageBody"])
    store, _ = install_bounded_dynamo(monkeypatch)
    asyncio.run(
        save_gap_result(
            store,
            "saved",
            "solar",
            [_need("Gap")],
            profile=_profile(),
            keep_findings=not keep if override else keep,
        )
    )
    pipeline = FakePipeline()
    pipeline.router = _router(keep, stage)
    prepare = AsyncMock(wraps=pipeline.gap_stages.prepare)
    monkeypatch.setattr(pipeline.gap_stages, "prepare", prepare)
    install_runtime(monkeypatch, pipeline, store, request)
    monkeypatch.setattr(_gap_actions, "localise_paths", AsyncMock(return_value=[]))
    monkeypatch.setattr(handler, "_validate_and_start", lambda *_: "not_required")
    monkeypatch.setattr(handler, "_publish", lambda *_: None)
    ctx = FakeDurableContext()
    result = handler.handler(event, ctx)
    assert handler.handler(event, FakeDurableContext(_journal=ctx._journal.copy())) == result
    prepare.assert_awaited_once()
    assert prepare.await_args.kwargs["keep_findings"] is keep


def test_invalid_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    aws = _fake_boto3()
    _patch(monkeypatch, aws)
    body = {**_restart(False), "keep_findings": "false"}
    assert enqueue_handler.handler(_auth_event("u1", "free", body), None)["statusCode"] == 400
    aws.resource.assert_not_called()
    with pytest.raises(ValueError):
        OrchestrateRequest(**body)
