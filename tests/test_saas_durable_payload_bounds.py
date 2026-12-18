"""Every SaaS durable step return and handler return stays strictly bounded under 256 KiB."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _durable_fakes import FakeDurableContext
from _saas_helpers import _DONE, FakePipeline, FakeRouter, FakeStore, _evt, _tc, install_runtime

from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.idea import IdeationProposal
from whitespace.schemas.profile import ProfessionalProfile, ProjectSummary
from whitespace.store.base import GapRun

_MAX_STEP_BYTES = 64_000


def _huge_profile() -> ProfessionalProfile:
    projects = [
        ProjectSummary(
            name=f"Project-{i}",
            description="Detailed engineering deliverable " * 250,
            technologies=[f"skill-{i}"],
        )
        for i in range(200)
    ]
    return ProfessionalProfile(
        hard_skills=[f"skill-{i}" for i in range(50)],
        domain_knowledge=["solid state batteries"],
        past_projects=projects,
    )


def _huge_needs() -> list[UnmetNeed]:
    return [
        UnmetNeed(
            title=f"Gap-{i}",
            description="Large technical gap analysis narrative " * 350,
            current_state="Current baseline " * 200,
            why_unmet="Bottleneck explanation " * 200,
        )
        for i in range(14)
    ]


def _huge_proposals() -> list[IdeationProposal]:
    return [
        IdeationProposal(
            title=f"Proposal-{i}",
            problem_statement="Large problem statement " * 1000,
            technical_approach="Detailed technical approach " * 1000,
            why_this_person="Expertise match " * 500,
            differentiation_from_prior_art="Novel differentiation " * 500,
            limitations="Key limitations " * 500,
        )
        for i in range(14)
    ]


def _assert_all_steps_bounded(ctx: FakeDurableContext) -> None:
    for step_name, payload in ctx._journal.items():
        size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        assert size <= _MAX_STEP_BYTES, f"Step {step_name} serialized to {size} bytes"


def test_large_extract_and_gap_finish_keep_all_durable_steps_and_return_bounded(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _actions
    import _gap_actions
    import _gap_step
    import handler

    profile = _huge_profile()
    needs = _huge_needs()
    assert len(profile.model_dump_json().encode("utf-8")) > 1_000_000
    assert len(json.dumps([n.model_dump() for n in needs]).encode("utf-8")) > 300_000

    pipeline = FakePipeline(needs=needs)
    pipeline.extract_profile = AsyncMock(return_value=profile)  # type: ignore[method-assign]
    pipeline.gap_stages.finish = AsyncMock(  # type: ignore[method-assign]
        return_value={"needs": [n.model_dump() for n in needs]}
    )
    pipeline.router = FakeRouter([_tc("extract_profile"), _tc("run_gap_analysis"), _DONE])
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    monkeypatch.setattr(_actions, "localise_paths", AsyncMock(return_value=["/tmp/cv.txt"]))
    monkeypatch.setattr(_gap_actions, "localise_paths", AsyncMock(return_value=["/tmp/cv.txt"]))
    monkeypatch.setattr(handler, "check_upload_sizes", lambda keys, _u: {"objects": {}})
    monkeypatch.setattr(handler, "_validate_and_start", lambda _j, _u: "not_required")
    monkeypatch.setattr(_gap_step, "_convert_reservation", lambda *_a: None)

    published: list[dict[str, Any]] = []
    monkeypatch.setattr(handler, "_publish", lambda _jid, res: published.append(res))

    ctx = FakeDurableContext()
    event = _evt(
        "job-huge-gap",
        "Analyse",
        user_id="u1",
        domain="batteries",
        profile_paths=["uploads/u1/cv.txt"],
    )
    returned = handler.handler(event, ctx)

    _assert_all_steps_bounded(ctx)
    ret_size = len(json.dumps(returned, ensure_ascii=False).encode("utf-8"))
    assert ret_size <= _MAX_STEP_BYTES
    assert returned["status"] == "awaiting_selection"
    assert returned["result_key"] == "results/job-huge-gap.json"
    assert returned["needs_count"] == 14
    # Full untruncated result was written to S3 via _publish.
    assert len(published) == 1
    assert len(published[0]["needs"]) == 14


def test_large_rehydrate_and_ideation_finish_keep_all_durable_steps_bounded(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import handler

    profile = _huge_profile()
    needs = _huge_needs()
    proposals = _huge_proposals()
    assert len(json.dumps([p.model_dump() for p in proposals]).encode("utf-8")) > 400_000

    prior_run = GapRun(
        run_id="gap-prev",
        timestamp=datetime.now(UTC),
        needs=needs,
        domain="batteries",
        profile=profile,
    )
    pipeline = FakePipeline(needs=needs, proposals=proposals)
    pipeline.ideation_stages.finish = AsyncMock(  # type: ignore[method-assign]
        return_value={"proposals": [p.model_dump() for p in proposals]}
    )
    pipeline.router = FakeRouter([_tc("run_ideation", {"selected_titles": ["Gap-0"]}), _DONE])
    install_runtime(monkeypatch, pipeline, FakeStore(gap_run=prior_run), request)
    monkeypatch.setattr(handler, "_validate_and_start", lambda _j, _u: "not_required")

    published: list[dict[str, Any]] = []
    monkeypatch.setattr(handler, "_publish", lambda _jid, res: published.append(res))

    ctx = FakeDurableContext()
    event = _evt(
        "job-huge-idea",
        "Ideate",
        user_id="u1",
        selected_titles=["Gap-0"],
    )
    returned = handler.handler(event, ctx)

    _assert_all_steps_bounded(ctx)
    ret_size = len(json.dumps(returned, ensure_ascii=False).encode("utf-8"))
    assert ret_size <= _MAX_STEP_BYTES
    assert returned["status"] == "done"
    assert returned["result_key"] == "results/job-huge-idea.json"
    assert returned["proposals_count"] == 14
    assert len(published) == 1
    assert len(published[0]["proposals"]) == 14
