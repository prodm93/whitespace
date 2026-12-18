"""SaaS pipeline action tests: ideation, gap analysis, result computation."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from _saas_helpers import FakePipeline, FakeStore, _need, _profile, install_runtime


@pytest.fixture(autouse=True)
async def patch_actions(monkeypatch: Any, request: Any) -> FakePipeline:
    import _actions
    import _runtime

    fake = FakePipeline()
    install_runtime(monkeypatch, fake, FakeStore(), request)
    monkeypatch.setattr(
        _actions, "localise_paths", AsyncMock(side_effect=lambda paths, _owner: paths)
    )
    await _runtime.open_run("u1")
    return fake


@pytest.fixture()
def pipeline(patch_actions: FakePipeline) -> FakePipeline:
    return patch_actions


# --- _ideation_action ---


@pytest.mark.protects("gap-selection-user-only")
async def test_ideation_no_sidecar_is_guardrail_not_block() -> None:
    from _actions import _ideation_action

    session = {
        "profile": _profile().model_dump(),
        "needs": [_need("Gap A").model_dump()],
        "user_selected_titles": [],
        "gap_run_id": "",
    }
    r = await _ideation_action("j1", session, {"selected_titles": ["Gap A"]}, False)
    assert r["session_updates"].get("blocked_reason") is None
    assert "sidecar" in r["summary"]


@pytest.mark.protects("gap-selection-user-only")
async def test_ideation_wrong_titles_is_guardrail_not_block() -> None:
    from _actions import _ideation_action

    session = {
        "profile": _profile().model_dump(),
        "needs": [_need("Gap A").model_dump()],
        "user_selected_titles": ["Gap B"],
        "gap_run_id": "",
    }
    r = await _ideation_action("j1", session, {"selected_titles": ["Gap A"]}, False)
    assert r["session_updates"].get("blocked_reason") is None
    assert "confirmed" in r["summary"]


@pytest.mark.protects("missing-input-blocks-with-reason")
async def test_ideation_no_needs_sets_blocked_reason() -> None:
    from _actions import _ideation_action

    session = {
        "profile": _profile().model_dump(),
        "needs": [],
        "user_selected_titles": ["Gap A"],
        "gap_run_id": "",
    }
    r = await _ideation_action("j1", session, {"selected_titles": ["Gap A"]}, False)
    assert r["session_updates"].get("blocked_reason") is not None


@pytest.mark.protects("missing-input-blocks-with-reason")
async def test_ideation_no_profile_sets_blocked_reason() -> None:
    from _actions import _ideation_action

    session = {
        "profile": None,
        "needs": [_need("Gap A").model_dump()],
        "user_selected_titles": ["Gap A"],
        "gap_run_id": "",
    }
    r = await _ideation_action("j1", session, {"selected_titles": ["Gap A"]}, False)
    assert r["session_updates"].get("blocked_reason") is not None


async def test_ideation_valid_sidecar_calls_pipeline(
    pipeline: FakePipeline,
) -> None:
    from _actions import _ideation_action

    session = {
        "profile": _profile().model_dump(),
        "needs": [_need("Gap A").model_dump()],
        "user_selected_titles": ["Gap A"],
        "gap_run_id": "r1",
    }
    r = await _ideation_action("j1", session, {"selected_titles": ["Gap A"]}, False)
    assert pipeline.ideate_calls == 1
    assert r["session_updates"].get("blocked_reason") is None
    assert r["session_updates"].get("proposals")


@pytest.fixture()
def gap_downloads(monkeypatch: Any) -> AsyncMock:
    import _gap_actions

    fake = AsyncMock(
        side_effect=lambda paths, _owner, **_kw: [f"/tmp/{p.rsplit('/', 1)[1]}" for p in paths]
    )
    monkeypatch.setattr(_gap_actions, "localise_paths", fake)
    return fake


@pytest.mark.protects("missing-input-blocks-with-reason")
async def test_gap_prepare_with_no_profile_blocks_with_todays_text(
    gap_downloads: AsyncMock,
) -> None:
    from _budget import Deadline
    from _gap_actions import _gap_prepare_action

    r = await _gap_prepare_action("j1", {"profile": None, "domain": "AI"}, False, Deadline(60))

    assert r == {"blocked": "Cannot run: no profile. Call extract_profile first."}
    gap_downloads.assert_not_awaited()


@pytest.mark.protects("missing-input-blocks-with-reason")
async def test_gap_prepare_with_no_domain_blocks_with_todays_text(gap_downloads: AsyncMock) -> None:
    from _budget import Deadline
    from _gap_actions import _gap_prepare_action

    session = {"profile": _profile().model_dump(), "domain": ""}
    r = await _gap_prepare_action("j1", session, False, Deadline(60))

    assert r == {"blocked": "Cannot run: no domain. Call stage(domain=...) first."}
    gap_downloads.assert_not_awaited()


async def test_gap_prepare_gets_the_profile_files_then_the_domain_files_once_each(
    pipeline: FakePipeline, gap_downloads: AsyncMock
) -> None:
    from _budget import Deadline
    from _gap_actions import _gap_prepare_action

    session = {
        "profile": _profile().model_dump(),
        "domain": "AI",
        "profile_paths": ["uploads/u1/cv.pdf", "uploads/u1/notes.txt"],
        "doc_paths": ["uploads/u1/paper.pdf", "uploads/u1/cv.pdf"],
    }
    r = await _gap_prepare_action("j1", session, False, Deadline(60))

    keys = ["uploads/u1/cv.pdf", "uploads/u1/notes.txt", "uploads/u1/paper.pdf"]
    gap_downloads.assert_awaited_once_with(keys, "u1", manifest={})
    assert pipeline.gap_stages.calls[0] == (
        "prepare",
        ["/tmp/cv.pdf", "/tmp/notes.txt", "/tmp/paper.pdf"],
    )
    assert r == {"blocked": None}


async def test_extract_profile_downloads_as_the_tenant_of_the_open_run() -> None:
    import _actions
    from _actions import _extract_profile_action

    await _extract_profile_action({"profile_paths": ["uploads/u1/cv.pdf"]})

    _actions.localise_paths.assert_awaited_once_with(["uploads/u1/cv.pdf"], "u1")  # type: ignore[attr-defined]
