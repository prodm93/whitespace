"""SaaS invocation reserve handovers, lazy bounded connection open, and stage recovery."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from _saas_helpers import (
    FakePipeline,
    FakeStore,
    install_runtime,
)
from _saas_stage_fakes import FakeBucket, install_bucket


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
