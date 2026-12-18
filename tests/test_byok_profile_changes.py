"""Domain edits retain the uploaded profile, even during extraction or a failed analysis."""

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _saas_helpers import _DONE, FakePipeline, FakeRouter, _need, _tc

from whitespace.api.handlers import _run_orchestrator, register_handlers
from whitespace.api.state import AppState
from whitespace.orchestration._run_records import save_gap_result
from whitespace.queue.local_queue import LocalAsyncQueue
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.store.sqlite_store import SqliteSessionStore


@pytest.mark.parametrize("order", ["staged", "during", "empty", "saved", "replacement"])
async def test_profile_changes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, order: str) -> None:
    state = AppState()
    monkeypatch.setattr("whitespace.api.state.app_state", state)
    store = SqliteSessionStore(tmp_path / "db")
    state.set_store(store)
    old = ProfessionalProfile(hard_skills=["old"])
    current = ProfessionalProfile(hard_skills=["current"])
    await save_gap_result(store, "old", "old", [_need("old")], profile=old)
    queue = LocalAsyncQueue()
    register_handlers(queue)

    async def ingest(name: str, paths: list[str]) -> None:
        await queue._handlers["ingest"](
            name,
            {"profile_paths": paths, "domain_paths": [name + ".txt"], "domain_keywords": [name]},
        )

    async def run(name: str, pipeline: Any) -> None:
        pipeline.pending_questions = AsyncMock(return_value=None)
        calls = (
            [_tc("extract_profile")] if name == "a" or order in ("staged", "replacement") else []
        )
        pipeline.router = FakeRouter([*calls, _tc("run_gap_analysis"), _DONE])
        await _run_orchestrator(name, {"ingest_job_id": name, "ask_questions": False}, pipeline)

    second: Any = FakePipeline()
    second.analyse_gaps = AsyncMock(return_value=[_need("y")])
    replacement = ProfessionalProfile(hard_skills=["replacement"])
    expected = replacement if order == "replacement" else current
    second.extract_profile = AsyncMock(return_value=expected)

    async def restage() -> None:
        await ingest("y", ["b.pdf"] if order == "replacement" else [])

    async def extract(paths: list[str]) -> ProfessionalProfile:
        assert paths == ["a.pdf"]
        await restage()
        return current

    async def save(
        profile: ProfessionalProfile, domain: str, paths: list[str], **kwargs: Any
    ) -> list[Any]:
        assert (profile, domain, paths) == (current, "a", ["a.pdf", "a.txt"])
        if order == "during":
            await run("y", second)
        needs = [] if order == "empty" else [_need("a")]
        await save_gap_result(store, "a", domain, needs, profile=profile)
        return needs

    await ingest("a", ["a.pdf"])
    if order == "staged":
        await restage()
    else:
        first: Any = FakePipeline()
        first.extract_profile = extract
        first.analyse_gaps = save
        await run("a", first)
    if order != "during":
        assert not state.is_ingest_consumed()
        await run("y", second)
    path = "b.pdf" if order == "replacement" else "a.pdf"
    assert second.analyse_gaps.await_args.args == (expected, "y", [path, "y.txt"])
    assert state.get_profile() == expected
    assert state.is_ingest_consumed()
