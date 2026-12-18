"""Stage-state 403/412 handling, terminal SecretsError handling, and mid-job handovers."""

from __future__ import annotations

from typing import Any

import pytest
from _saas_bucket_fakes import FakeBucket, install_bucket
from _saas_helpers import (
    FakePipeline,
    FakeStore,
    install_runtime,
)


def test_stage_exists_handles_403_missing_and_save_stage_preserves_first_on_412(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _runtime
    from _stage_state import load_stage, save_stage, stage_exists

    install_runtime(monkeypatch, FakePipeline(), FakeStore(), request)
    bucket = FakeBucket(missing_code="AccessDenied")
    install_bucket(monkeypatch, bucket)
    _runtime.run(_runtime.open_run("u1"))

    assert _runtime.run(stage_exists("job-1", "searched")) is False
    assert _runtime.run(save_stage("job-1", "searched", {"v": 1})) is True
    assert _runtime.run(stage_exists("job-1", "searched")) is True
    assert _runtime.run(save_stage("job-1", "searched", {"v": 2})) is False
    assert _runtime.run(load_stage("job-1", "searched")) == {"v": 1}
