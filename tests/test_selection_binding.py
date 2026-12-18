"""Keep a checkbox selection attached to the saved run that supplied its titles."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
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
    _proposal,
    _tc,
    install_runtime,
)

from whitespace.api.handlers import _run_orchestrator
from whitespace.api.state import AppState
from whitespace.orchestration._run_records import save_gap_result
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.store.sqlite_store import SqliteSessionStore

_SELECTION = {"intent": "Ideate", "selected_titles": ["Shared"], "gap_run_id": "a"}


async def _seed(store: Any, replaced: bool) -> None:
    now = datetime.now(UTC)
    for i, key in enumerate(["a", "b"] if replaced else ["a"]):
        need = _need("Shared")
        need.description = key
        await save_gap_result(
            store,
            key,
            key,
            [need],
            profile=ProfessionalProfile(hard_skills=[key]),
            timestamp=now + timedelta(seconds=i),
        )


def _pipeline() -> Any:
    p: Any = FakePipeline()
    p.router = FakeRouter(
        [_tc("get_status"), _tc("run_ideation", {"selected_titles": ["Shared"]}), _DONE]
    )
    return p


@pytest.mark.parametrize("replaced", [False, True])
async def test_local_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replaced: bool
) -> None:
    state = AppState()
    monkeypatch.setattr("whitespace.api.state.app_state", state)
    store = SqliteSessionStore(tmp_path / "db")
    state.set_store(store)
    await _seed(store, replaced)
    p = _pipeline()
    p.pending_questions = AsyncMock(return_value=None)
    p.ideate = AsyncMock(return_value=[_proposal("Idea")])
    result = await _run_orchestrator("j", {**_SELECTION, "ask_questions": False}, p)
    if replaced:
        assert (
            result["reason"]
            == "The saved gap run changed. Reload the latest results and select again."
        )
        assert result["status"] == "blocked" and p.router._i == 0
        p.ideate.assert_not_awaited()
    else:
        call = p.ideate.await_args
        assert call.args[0][0].description == "a" and call.args[1].hard_skills == ["a"]
        assert call.kwargs["gap_run_id"] == "a"


@pytest.mark.parametrize("replaced", [False, True])
def test_durable_selection(monkeypatch: pytest.MonkeyPatch, request: Any, replaced: bool) -> None:
    import handler

    with monkeypatch.context() as patch:
        client = _fake_boto3()
        _patch(patch, client)
        response = enqueue_handler.handler(_auth_event("u1", "free", _SELECTION), None)
        assert response["statusCode"] == 200
        event = json.loads(client.client.return_value.send_message.call_args.kwargs["MessageBody"])
    store, _ = install_bounded_dynamo(monkeypatch)
    asyncio.run(_seed(store, replaced))
    p = _pipeline()
    install_runtime(monkeypatch, p, store, request)
    monkeypatch.setattr(handler, "_validate_and_start", lambda *_: "not_required")
    monkeypatch.setattr(handler, "_publish", lambda *_: None)
    ctx = FakeDurableContext()
    result = handler.handler(event, ctx)
    assert handler.handler(event, FakeDurableContext(_journal=ctx._journal.copy())) == result
    assert event["payload"]["gap_run_id"] == "a"
    if replaced:
        assert (
            result["reason"]
            == "The saved gap run changed. Reload the latest results and select again."
        )
        assert result["status"] == "blocked" and p.router._i == 0 and not p.ideate_calls
    else:
        assert p.ideation_stages.calls[-1][1][1] == "a" and p.ideate_calls == 1


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"gap_run_id": 42},
        {"gap_run_id": "a", "fresh_start": True},
        {"gap_run_id": "a", "selected_titles": "Shared"},
    ],
)
def test_invalid_selection_before_reservation(
    monkeypatch: pytest.MonkeyPatch, extra: dict[str, Any]
) -> None:
    client = _fake_boto3()
    _patch(monkeypatch, client)
    body = {"intent": "Ideate", "selected_titles": ["Shared"], **extra}
    assert enqueue_handler.handler(_auth_event("u1", "free", body), None)["statusCode"] == 400
    client.resource.assert_not_called()
    client.client.assert_not_called()
