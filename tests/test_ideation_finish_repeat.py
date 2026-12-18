"""A finish step run again after its save returns the saved run, whatever a new run would give."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _fake_sessions_table import install_sessions_table

from whitespace.schemas.profile import ProfessionalProfile
from whitespace.store.base import IdeaRun
from whitespace.store.dynamo_store import DynamoSessionStore
from whitespace.store.sqlite_store import SqliteSessionStore


async def test_a_finish_run_again_after_its_save_returns_the_saved_proposals(
    tmp_path: Path,
) -> None:
    from test_ideation_halves import _NEED, _council

    from whitespace.orchestration._ideation_stages import IdeationStages

    store = SqliteSessionStore(tmp_path / "s.db")
    council = _council()

    async def context_for(fresh_start: bool) -> str:
        return "Graph context"

    stages = IdeationStages(council.graph, store, context_for)
    state: dict[str, Any] = json.loads(
        json.dumps(await stages.first([_NEED], ProfessionalProfile(), fresh_start=False))
    )
    first = await stages.finish(state, run_id="job-1-ideation-0-0", gap_run_id="g", job_id="job-1")
    empty = AsyncMock(return_value=([], []))
    council.graph.run_second_half = empty  # type: ignore[method-assign]

    again = await stages.finish(state, run_id="job-1-ideation-0-0", gap_run_id="g", job_id="job-1")

    assert first["proposals"]
    assert again == first
    assert empty.await_count == 0
    (run,) = await store.list_idea_runs()
    assert [p.title for p in run.proposals] == [p["title"] for p in first["proposals"]]


def test_the_dynamo_store_reads_a_run_through_its_index_row_consistently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    table = install_sessions_table(monkeypatch)
    table.page_size = 1
    store = DynamoSessionStore("sessions", "us-east-1", owner="user_a")
    for day in (1, 2, 3):
        run = IdeaRun(
            run_id=f"idea-{day}", gap_run_id="gap-a", timestamp=datetime(2026, 7, day, tzinfo=UTC)
        )
        asyncio.run(store.save_idea_run(run))

    found = asyncio.run(store.get_idea_run("idea-2"))
    missing = asyncio.run(store.get_idea_run("missing"))

    assert found is not None
    assert (found.run_id, found.timestamp) == ("idea-2", datetime(2026, 7, 2, tzinfo=UTC))
    assert missing is None
    assert table.query_calls == 0
    assert table.get_reads == [True, True, True]
