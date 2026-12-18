"""Shared test doubles for SaaS pipeline orchestrator tests."""

from __future__ import annotations

import sys
import time
import types
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from _durable_fakes import FakeDurableContext as FakeDurableContext
from _durable_fakes import install_sdk_stubs
from _saas_stage_fakes import (
    FakeBucket,
    FakeGapStages,
    FakeIdeationStages,
    install_bucket,
)

from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.idea import IdeationProposal
from whitespace.schemas.profile import ProfessionalProfile

_HANDLER_DIR = str(
    Path(__file__).parent.parent / "deploy" / "aws" / "lambda" / "pipeline_orchestrator"
)
if _HANDLER_DIR not in sys.path:
    sys.path.insert(0, _HANDLER_DIR)


# --- Test doubles ---


def _need(title: str) -> UnmetNeed:
    return UnmetNeed(title=title, description="d", current_state="c", why_unmet="w")


def _proposal(title: str) -> IdeationProposal:
    return IdeationProposal(
        title=title,
        problem_statement="p",
        technical_approach="t",
        why_this_person="y",
        differentiation_from_prior_art="d",
        limitations="l",
    )


def _profile() -> ProfessionalProfile:
    return ProfessionalProfile(hard_skills=["Python"], domain_knowledge=["patents"])


class FakePipeline:
    def __init__(
        self,
        needs: list[UnmetNeed] | None = None,
        proposals: list[IdeationProposal] | None = None,
    ) -> None:
        self.needs = needs or [_need("Gap A")]
        self.proposals = proposals or [_proposal("Idea X")]
        self.gap_stages = FakeGapStages()
        self.ideation_stages = FakeIdeationStages()
        self.router = FakeRouter([])

    async def extract_profile(self, _paths: list[str]) -> ProfessionalProfile:
        return _profile()

    @property
    def analyse_calls(self) -> int:
        return self.gap_stages.finished

    @property
    def ideate_calls(self) -> int:
        return self.ideation_stages.finished

    async def query(self, question: str) -> str:
        return f"answer: {question}"


class FakeRouter:
    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._resp = responses
        self._i = 0

    async def call(self, **_kw: Any) -> dict[str, Any]:
        if not self._resp:
            return {
                "content": "done",
                "tool_calls": [],
                "stop_reason": "end",
            }
        r = self._resp[min(self._i, len(self._resp) - 1)]
        self._i += 1
        return r


class FakeStore:
    def __init__(self, gap_run: Any = None) -> None:
        self._gap_run = gap_run

    async def get_latest_gap_run(self) -> Any:
        return self._gap_run


def install_runtime(monkeypatch: Any, pipeline: Any, store: Any, request: Any) -> None:
    """Point the pipeline function's runtime at fakes; nothing connects or reads ``.env``."""
    install_sdk_stubs(monkeypatch)
    import _runtime
    from _runtime_helpers import FakeShared

    from whitespace.config import Config

    install_bucket(monkeypatch, FakeBucket())
    monkeypatch.setattr(_runtime, "build_shared", lambda _config: FakeShared())
    monkeypatch.setattr(
        _runtime, "Pipeline", types.SimpleNamespace(from_shared=lambda *_a, **_kw: pipeline)
    )
    monkeypatch.setattr(_runtime, "_build_session_store", lambda _config, _owner: store)

    async def _load_config() -> Config:
        return Config(_env_file=None, mode="saas")

    monkeypatch.setattr(_runtime, "load_config", _load_config)
    for name in ("_shared", "_run", "_store", "_owner", "_loop"):
        monkeypatch.setattr(_runtime, name, None)
    monkeypatch.setattr(_runtime, "_reopen_for", None)
    monkeypatch.setattr(_runtime, "_pending_opener", None)
    monkeypatch.setattr(_runtime, "_kept_tasks", set())

    def _close_test_loop() -> None:
        loop = _runtime._loop
        if loop is not None and not loop.is_closed():
            loop.close()

    request.addfinalizer(_close_test_loop)


def fake_runtime(monkeypatch: Any, request: Any) -> types.ModuleType:
    """Return the runtime module of the pipeline function, pointed at fakes."""
    import _runtime

    install_runtime(monkeypatch, FakePipeline(), FakeStore(), request)
    return _runtime


def _tc(name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "content": "",
        "tool_calls": [{"id": "t0", "name": name, "arguments": args or {}}],
        "stop_reason": "tool_use",
    }


_DONE: dict[str, Any] = {
    "content": "ok",
    "tool_calls": [],
    "stop_reason": "end",
}


def _handler_boto3(*, with_reservation: bool = False) -> MagicMock:
    fb = MagicMock()
    fb.client.return_value.head_object.return_value = {"ContentLength": 10, "ETag": '"test-etag"'}
    if with_reservation:
        fb.resource.return_value.Table.return_value.get_item.return_value = {
            "Item": {
                "reservation_status": "pending",
                "reservation_expires_at": int(time.time()) + 3600,
                "user_id": "u1",
            }
        }
    return fb


def _evt(job_id: str, intent: str, **kw: Any) -> dict:
    return {
        "job_id": job_id,
        "payload": {
            "intent": intent,
            "user_id": kw.get("user_id", ""),
            "selected_titles": list(kw.get("selected_titles", [])),
            "fresh_start": bool(kw.get("fresh_start", False)),
            "profile_paths": list(kw.get("profile_paths", [])),
            "doc_paths": list(kw.get("doc_paths", [])),
            "domain": kw.get("domain", ""),
            "keep_findings": bool(kw.get("keep_findings", False)),
        },
    }
