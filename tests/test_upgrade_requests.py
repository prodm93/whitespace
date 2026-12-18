"""A saved preference survives simultaneous reads on the first visit after an upgrade."""

import asyncio
from pathlib import Path

import aiosqlite
import pytest
from httpx import ASGITransport, AsyncClient

from whitespace.api.app import create_app
from whitespace.config import Config
from whitespace.store._sqlite_rows import _SCHEMA


@pytest.mark.parametrize("shared_app", [True, False])
async def test_simultaneous_reload_upgrades_only_once(tmp_path: Path, shared_app: bool) -> None:
    path = tmp_path / "prior.db"
    prior = _SCHEMA.replace(", keep_findings INTEGER NOT NULL DEFAULT 0", "")
    assert prior != _SCHEMA
    async with aiosqlite.connect(path) as db:
        await db.executescript(prior)
        await db.execute(
            "INSERT INTO gap_runs (run_id, timestamp, needs_json) VALUES (?, ?, ?)",
            ("saved", "2025-01-01T00:00:00", "[]"),
        )
        await db.commit()

    config = Config(_env_file=None, sqlite_db_path=str(path))
    app = create_app(config)
    other = app if shared_app else create_app(config)
    async with (
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as first,
        AsyncClient(transport=ASGITransport(app=other), base_url="http://test") as second,
    ):
        results = await asyncio.gather(
            first.get("/api/runs/latest"), second.get("/api/runs/latest")
        )
    for response in results:
        assert response.status_code == 200
        gap = response.json()["gap_run"]
        assert gap["run_id"] == "saved"
        assert gap["keep_findings"] is False
