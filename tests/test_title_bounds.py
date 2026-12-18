"""Byte-bounded title previews across rehydrate, gap finish, ideation, and publish."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _durable_fakes import FakeDurableContext
from _journal import _assert_steps_bounded
from _saas_helpers import _DONE, FakePipeline, FakeRouter, FakeStore, _evt, _tc, install_runtime

from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.idea import IdeationProposal
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.store.base import GapRun


def _long_needs(width: int = 14_000, count: int = 14) -> list[UnmetNeed]:
    return [
        UnmetNeed(
            title=f"Gap-{i}-" + ("課" * width),
            description="x" * 2_000,
            current_state="state",
            why_unmet="why",
        )
        for i in range(count)
    ]


def _long_proposals(width: int = 14_000, count: int = 14) -> list[IdeationProposal]:
    return [
        IdeationProposal(
            title=f"Idea-{i}-" + ("課" * width),
            problem_statement="p" * 2_000,
            technical_approach="t" * 2_000,
            why_this_person="w",
            differentiation_from_prior_art="d",
            limitations="l",
        )
        for i in range(count)
    ]


def test_long_cjk_titles_stay_bounded_in_gap_finish_and_publish_full(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _gap_actions
    import _gap_step
    import handler

    needs = _long_needs(width=14_000, count=14)
    pipeline = FakePipeline(needs=needs)
    pipeline.gap_stages.finish = AsyncMock(  # type: ignore[method-assign]
        return_value={"needs": [n.model_dump() for n in needs]}
    )
    pipeline.router = FakeRouter([_tc("run_gap_analysis"), _DONE])
    prior = GapRun(
        run_id="prev",
        timestamp=datetime.now(UTC),
        needs=[],
        domain="solar",
        profile=ProfessionalProfile(hard_skills=["Si"]),
    )
    install_runtime(monkeypatch, pipeline, FakeStore(gap_run=prior), request)
    monkeypatch.setattr(_gap_actions, "localise_paths", AsyncMock(return_value=[]))
    monkeypatch.setattr(handler, "_validate_and_start", lambda *_a: "not_required")
    monkeypatch.setattr(_gap_step, "_convert_reservation", lambda *_a: None)

    published: list[dict[str, Any]] = []
    monkeypatch.setattr(handler, "_publish", lambda _j, res: published.append(res))

    ctx = FakeDurableContext()
    out = handler.handler(
        _evt("j-cjk-gap", "Analyse", user_id="u1", domain="solar"),
        ctx,
    )

    _assert_steps_bounded(ctx)
    assert out["status"] == "awaiting_selection"
    assert out["needs_count"] == 14
    assert len(published) == 1
    assert [n["title"] for n in published[0]["needs"]] == [n.title for n in needs]


def test_long_cjk_titles_rehydrate_select_ideate_and_publish_untruncated(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import handler

    needs = _long_needs(width=5_000, count=14)
    proposals = _long_proposals(width=14_000, count=14)
    chosen_title = needs[3].title
    prior = GapRun(
        run_id="gap-long",
        timestamp=datetime.now(UTC),
        needs=needs,
        domain="solar",
        profile=ProfessionalProfile(hard_skills=["Si"]),
    )
    pipeline = FakePipeline(needs=needs, proposals=proposals)
    pipeline.ideation_stages.finish = AsyncMock(  # type: ignore[method-assign]
        return_value={"proposals": [p.model_dump() for p in proposals]}
    )
    pipeline.router = FakeRouter(
        [
            _tc("get_status"),
            _tc("run_ideation", {"selected_titles": [chosen_title]}),
            _tc("run_ideation", {"selected_titles": [chosen_title]}),
            _DONE,
        ]
    )
    install_runtime(monkeypatch, pipeline, FakeStore(gap_run=prior), request)
    monkeypatch.setattr(handler, "_validate_and_start", lambda *_a: "not_required")

    published: list[dict[str, Any]] = []
    monkeypatch.setattr(handler, "_publish", lambda _j, res: published.append(res))

    ctx = FakeDurableContext()
    out = handler.handler(
        _evt("j-cjk-idea", "Ideate", user_id="u1", selected_titles=[chosen_title]),
        ctx,
    )

    _assert_steps_bounded(ctx)
    assert out["status"] == "done"
    assert out["proposals_count"] == 28
    assert len(published) == 1
    assert len(published[0]["proposals"]) == 28
    assert published[0]["proposals"][0]["title"] == proposals[0].title


async def test_query_action_and_previews_bound_utf8_bytes_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import _actions
    import _artifacts

    class _HugeQueryPipeline:
        async def query(self, _q: str) -> str:
            return "🚀" * 20_000

    monkeypatch.setattr(_actions, "get_pipeline", lambda: _HugeQueryPipeline())
    answer = await _actions._query_action("big?")
    assert len(answer.encode("utf-8")) <= 32_100
    assert answer.endswith("...")

    summary = _artifacts.bounded_summary("課" * 10_000)
    assert len(summary.encode("utf-8")) <= 8_100
    previews = _artifacts.bounded_title_previews([f"{i}-" + "課" * 5_000 for i in range(20)])
    assert len(json.dumps(previews, ensure_ascii=False).encode("utf-8")) <= 4_600


def test_ideation_first_refusal_stays_bounded_with_huge_cjk_selected_titles(
    monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import handler

    needs = _long_needs(width=14_000, count=14)
    prior = GapRun(
        run_id="gap-refuse",
        timestamp=datetime.now(UTC),
        needs=needs,
        domain="solar",
        profile=ProfessionalProfile(hard_skills=["Si"]),
    )
    pipeline = FakePipeline(needs=needs)
    pipeline.router = FakeRouter(
        [_tc("get_status"), _tc("run_ideation", {"selected_titles": ["Truncated..."]}), _DONE]
    )
    install_runtime(monkeypatch, pipeline, FakeStore(gap_run=prior), request)
    monkeypatch.setattr(handler, "_validate_and_start", lambda *_a: "not_required")
    monkeypatch.setattr(handler, "_publish", lambda *_a: None)

    ctx = FakeDurableContext()
    out = handler.handler(
        _evt(
            "j-cjk-refuse",
            "Ideate",
            user_id="u1",
            selected_titles=[n.title for n in needs],
        ),
        ctx,
    )

    _assert_steps_bounded(ctx)
    assert out["status"] == "blocked"
    assert pipeline.ideate_calls == 0
