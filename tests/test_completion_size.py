"""DynamoDB completion item size bounds under DynamoDB's 400 KiB per-item limit."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from _completion_helpers import gap_state, idea_state, install_bounded_dynamo

from whitespace.orchestration._gap_stage_finish import finish_gap_stage
from whitespace.orchestration._ideation_stages import IdeationStages
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.idea import IdeationProposal


def _cjk_need(index: int, chars: int = 5000) -> UnmetNeed:
    return UnmetNeed(
        title=f"需要-{index}",
        description="熱管理技術" * (chars // 5),
        current_state="現状",
        why_unmet="未解決",
    )


def _cjk_proposal(index: int, chars: int = 5000) -> IdeationProposal:
    return IdeationProposal(
        title=f"提案-{index}",
        problem_statement="光電変換素子" * (chars // 6),
        technical_approach="技術手法",
        why_this_person="適合",
        differentiation_from_prior_art="差別化",
        limitations="制限",
    )


async def test_dynamo_large_cjk_gap_completion_fits_400kib_and_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, _table = install_bounded_dynamo(monkeypatch)
    needs = [_cjk_need(i, chars=5000) for i in range(14)]
    discards = [
        {"title": f"棄却-{i}", "description": "熱" * 3000, "reason": "重複", "domain": "solar"}
        for i in range(6)
    ]

    council = MagicMock(run_second_half=AsyncMock(return_value=(needs, discards)))
    dedup = MagicMock()
    dedup.cached.return_value.__enter__ = MagicMock(return_value=None)
    dedup.cached.return_value.__exit__ = MagicMock(return_value=False)

    real_save_discards = store.save_discards
    store.save_discards = AsyncMock(side_effect=RuntimeError("cut after completion"))  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="cut after completion"):
        await finish_gap_stage(council, store, dedup, gap_state("run-cjk"))

    store.save_discards = real_save_discards  # type: ignore[method-assign]
    out = await finish_gap_stage(council, store, dedup, gap_state("run-cjk"))

    assert council.run_second_half.await_count == 1
    assert len(out["needs"]) == 14
    assert len(await store.list_discards("gap")) == 6


async def test_dynamo_large_cjk_idea_completion_fits_400kib_and_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, _table = install_bounded_dynamo(monkeypatch)
    proposals = [_cjk_proposal(i, chars=5000) for i in range(14)]
    discards = [
        {"title": f"棄却案-{i}", "description": "案" * 3000, "reason": "重複", "domain": "solar"}
        for i in range(6)
    ]
    council = MagicMock(run_second_half=AsyncMock(return_value=(proposals, discards)))
    stages = IdeationStages(council, store, AsyncMock(return_value="ctx"))

    out = await stages.finish(idea_state(), run_id="idea-cjk", gap_run_id="g1", job_id="j1")
    replayed = await stages.finish(idea_state(), run_id="idea-cjk", gap_run_id="g1", job_id="j1")

    assert council.run_second_half.await_count == 1
    assert len(out["proposals"]) == 14
    assert replayed == out
