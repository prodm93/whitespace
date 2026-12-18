"""An upload and its follow-up request must refer to the same staged documents."""

import asyncio
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _saas_helpers import _DONE, FakePipeline, FakeRouter, _need, _profile, _tc
from httpx import ASGITransport, AsyncClient

from whitespace.api.app import create_app
from whitespace.api.state import AppState
from whitespace.config import Config


@pytest.fixture
async def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    state = AppState()
    monkeypatch.setattr("whitespace.api.state.app_state", state)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    pipeline: Any = FakePipeline()
    pipeline.pending_questions = AsyncMock(return_value=None)
    pipeline.extract_profile = AsyncMock(return_value=_profile())
    pipeline.analyse_gaps = AsyncMock(return_value=[_need("Gap")])
    pipeline.router = FakeRouter([_tc("extract_profile"), _tc("run_gap_analysis"), _DONE])
    state._pipeline = pipeline
    app = create_app(Config(_env_file=None, sqlite_db_path=str(tmp_path / "db")))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, pipeline


async def _finish(client: AsyncClient, job: str) -> dict[str, Any]:
    async with asyncio.timeout(5):
        while True:
            data = (await client.get(f"/api/jobs/{job}")).json()
            if data["status"] == "completed":
                return data["result"]
            assert data["status"] != "failed", data
            await asyncio.sleep(0.01)


async def _upload(client: AsyncClient, name: str) -> str:
    response = await client.post(
        "/api/ingest",
        data={"domain": name},
        files={"profile_files": (name + ".txt", name.encode())},
    )
    job = response.json()["job_id"]
    assert (await _finish(client, job))["documents_staged"] == 1
    return job


@pytest.mark.parametrize("missing", [False, True])
async def test_superseded_upload_cannot_start_analysis(workspace: Any, missing: bool) -> None:
    client, pipeline = workspace
    first = await _upload(client, "a")
    second = await _upload(client, "b")

    async def analyse(job: str | None) -> dict[str, Any]:
        body = {"intent": "Run gap analysis", "ask_questions": False}
        if job:
            body["ingest_job_id"] = job
        response = await client.post("/api/orchestrate", json=body)
        job_id = response.json()["job_id"]
        result = await _finish(client, job_id)
        if result["status"] == "awaiting_selection":
            assert result["gap_run_id"] == job_id
        return result

    assert (await analyse(None if missing else first))["status"] == "blocked"
    pipeline.extract_profile.assert_not_awaited()
    pipeline.analyse_gaps.assert_not_awaited()
    assert (await analyse(second))["status"] == "awaiting_selection"
    _, domain, paths = pipeline.analyse_gaps.await_args.args
    assert domain == "b" and [Path(p).read_text() for p in paths] == ["b"]


@pytest.mark.protects("unsupported-document-refused")
@pytest.mark.parametrize("zone", ["profile_files", "domain_files"])
async def test_unsupported_upload_leaves_the_previous_job_untouched(
    workspace: Any, zone: str
) -> None:
    client, pipeline = workspace
    first = await _upload(client, "a")
    bad = await client.post(
        "/api/ingest",
        data={"domain": "b"},
        files=[("profile_files", ("new.txt", b"b")), (zone, ("new.rtf", b"x"))],
    )
    assert bad.status_code == 422
    assert "unsupported" in bad.json()["detail"].lower()
    start = await client.post(
        "/api/orchestrate",
        json={"intent": "Analyse", "ask_questions": False, "ingest_job_id": first},
    )
    assert (await _finish(client, start.json()["job_id"]))["status"] == "awaiting_selection"
    assert pipeline.analyse_gaps.await_args.args[1] == "a"


async def test_selection_requires_a_saved_run(workspace: Any) -> None:
    client, pipeline = workspace
    body = {"intent": "Ideate", "selected_titles": ["Gap"]}
    response = await client.post("/api/orchestrate", json=body)
    assert response.status_code == 422
    body["gap_run_id"] = "missing"
    response = await client.post("/api/orchestrate", json=body)
    result = await _finish(client, response.json()["job_id"])
    assert result["status"] == "blocked" and pipeline.router._i == 0


@pytest.mark.parametrize("during", [True, False])
async def test_upload_checked_before_and_after_startup(
    during: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from whitespace.api.handlers import register_handlers
    from whitespace.api.state import app_state
    from whitespace.queue.local_queue import LocalAsyncQueue

    queue = LocalAsyncQueue()
    register_handlers(queue)
    ingest = queue._handlers["ingest"]
    await ingest("first", {"profile_paths": ["a.pdf"]})
    pipeline = FakePipeline()

    async def build() -> FakePipeline:
        await ingest("second", {"profile_paths": ["b.pdf"]})
        return pipeline

    builder = AsyncMock(side_effect=build)
    monkeypatch.setattr(app_state, "_build_locked", builder)
    if not during:
        await ingest("second", {"profile_paths": ["b.pdf"]})
    result = await queue._handlers["orchestrate"]("job", {"ingest_job_id": "first"})
    assert result["status"] == "blocked"
    assert builder.await_count == int(during)
    assert pipeline.router._i == 0
