"""Raw finding retention belongs to one saved gap run."""

import json
from pathlib import Path

import aiosqlite

from whitespace.store._dynamo_items import item_to_gap_run
from whitespace.store.sqlite_store import SqliteSessionStore


async def test_existing_databases_default_to_no_retention(tmp_path: Path) -> None:
    path = tmp_path / "local.db"
    async with aiosqlite.connect(path) as db:
        await db.execute(
            "CREATE TABLE gap_runs(run_id TEXT PRIMARY KEY, timestamp TEXT, needs_json TEXT)"
        )
        await db.execute("INSERT INTO gap_runs VALUES ('old', '2025-01-01T00:00:00', '[]')")
        await db.commit()
    store = SqliteSessionStore(path)
    old = await store.get_gap_run("old")
    assert old is not None and old.keep_findings is False
    await store.save_gap_run(old.model_copy(update={"run_id": "new", "keep_findings": True}))
    reopened = SqliteSessionStore(path)
    assert {r.run_id: r.keep_findings for r in await reopened.list_gap_runs()} == {
        "old": False,
        "new": True,
    }


def test_legacy_dynamo_payload_defaults_to_no_retention() -> None:
    payload = json.dumps({"run_id": "legacy", "timestamp": "2025-01-01T00:00:00"})
    assert item_to_gap_run({"payload": payload}).keep_findings is False
