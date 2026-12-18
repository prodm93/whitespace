"""Large saved domains survive replay without occupying a durable step result."""

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _completion_helpers import install_bounded_dynamo
from _saas_helpers import (
    _DONE,
    FakeDurableContext,
    FakePipeline,
    FakeRouter,
    _evt,
    _need,
    _profile,
    _tc,
    install_runtime,
)

from whitespace.orchestration._run_records import save_gap_result


@pytest.mark.parametrize("override", ["", "request", "stage"])
def test_rehydrate_domain(monkeypatch: pytest.MonkeyPatch, request: Any, override: str) -> None:
    import _gap_actions
    import handler

    domain = "課" * 45000
    store, _ = install_bounded_dynamo(monkeypatch)
    asyncio.run(save_gap_result(store, "r", domain, [_need("Gap")], profile=_profile()))
    p = FakePipeline()
    steps = [_tc("stage", {"domain": "new"})] if override == "stage" else []
    p.router = FakeRouter([_tc("get_status"), *steps, _tc("run_gap_analysis"), _DONE])
    install_runtime(monkeypatch, p, store, request)
    monkeypatch.setattr(_gap_actions, "localise_paths", AsyncMock(return_value=[]))
    monkeypatch.setattr(handler, "_validate_and_start", lambda *_: "not_required")
    monkeypatch.setattr(handler, "_publish", lambda *_: None)
    event = _evt("job", "Analyse", user_id="u1", fresh_start=True)
    if override == "request":
        event["payload"]["domain"] = "new"
    ctx = FakeDurableContext()
    result = handler.handler(event, ctx)
    assert len(json.dumps(ctx._journal["rehydrate_session"])) < 32000
    assert result["gap_run_id"] == "job"
    assert handler.handler(event, FakeDurableContext(_journal=ctx._journal.copy())) == result
    assert p.gap_stages.domains == ["new" if override else domain]
