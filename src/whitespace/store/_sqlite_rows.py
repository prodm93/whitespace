"""SQLite schema, migration helpers, and row converters for the session store."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import aiosqlite

from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.idea import IdeationProposal
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.store.base import GapRun, IdeaRun

_SCHEMA = """
CREATE TABLE IF NOT EXISTS gap_runs (
    run_id TEXT PRIMARY KEY, timestamp TEXT NOT NULL, needs_json TEXT NOT NULL,
    domain TEXT, profile_json TEXT, keep_findings INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS idea_runs (
    run_id TEXT PRIMARY KEY, gap_run_id TEXT NOT NULL,
    selected_need_titles_json TEXT NOT NULL, timestamp TEXT NOT NULL,
    proposals_json TEXT NOT NULL, job_id TEXT,
    FOREIGN KEY (gap_run_id) REFERENCES gap_runs(run_id)
);

CREATE TABLE IF NOT EXISTS raw_findings (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
    found_at TEXT NOT NULL, finding_json TEXT NOT NULL, domain TEXT
);

CREATE TABLE IF NOT EXISTS discards (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
    kind TEXT NOT NULL, title TEXT NOT NULL,
    description TEXT NOT NULL, reason TEXT NOT NULL, domain TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS questions (
    question_id TEXT PRIMARY KEY, created_at TEXT NOT NULL,
    record_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_pauses (
    pause_id TEXT PRIMARY KEY, created_at TEXT NOT NULL,
    pause_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS empty_runs (
    kind TEXT NOT NULL, run_id TEXT NOT NULL,
    PRIMARY KEY (kind, run_id)
);

CREATE TABLE IF NOT EXISTS run_completions (
    kind TEXT NOT NULL, run_id TEXT NOT NULL, payload_json TEXT NOT NULL,
    PRIMARY KEY (kind, run_id)
);
"""

_ADDED_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("gap_runs", "domain", "domain TEXT"),
    ("raw_findings", "domain", "domain TEXT"),
    ("discards", "domain", "domain TEXT"),
    ("discards", "created_at", "created_at TEXT"),
    ("gap_runs", "profile_json", "profile_json TEXT"),
    ("gap_runs", "keep_findings", "keep_findings INTEGER NOT NULL DEFAULT 0"),
    ("idea_runs", "job_id", "job_id TEXT"),
)


async def ensure_added_columns(db: aiosqlite.Connection) -> None:
    """Upgrade existing tables without replacing saved runs."""
    # Serialize schema inspection and ALTER TABLE across first-use connections.
    await db.execute("BEGIN IMMEDIATE")
    for table, column, column_def in _ADDED_COLUMNS:
        cursor = await db.execute(f"PRAGMA table_info({table})")
        existing = {row[1] for row in await cursor.fetchall()}
        if existing and column not in existing:
            await db.execute(f"ALTER TABLE {table} ADD COLUMN {column_def}")
    cursor = await db.execute("PRAGMA table_info(idea_runs)")
    if await cursor.fetchall():
        await db.execute("CREATE INDEX IF NOT EXISTS idx_idea_runs_job_id ON idea_runs(job_id)")
    await db.commit()


def _where(conditions: list[tuple[str, Any]]) -> tuple[str, tuple[Any, ...]]:
    """Build a WHERE clause from (predicate, value) pairs."""
    if not conditions:
        return "", ()
    return " WHERE " + " AND ".join(pred for pred, _ in conditions), tuple(v for _, v in conditions)


def row_to_gap_run(row: aiosqlite.Row) -> GapRun:
    needs = [UnmetNeed.model_validate(n) for n in json.loads(row["needs_json"])]
    profile_json = row["profile_json"]
    return GapRun(
        run_id=row["run_id"],
        timestamp=datetime.fromisoformat(row["timestamp"]).replace(tzinfo=UTC),
        needs=needs,
        keep_findings=row["keep_findings"] == 1,
        domain=row["domain"],
        profile=ProfessionalProfile.model_validate_json(profile_json) if profile_json else None,
    )


def row_to_idea_run(row: aiosqlite.Row) -> IdeaRun:
    proposals = [IdeationProposal.model_validate(p) for p in json.loads(row["proposals_json"])]
    titles = json.loads(row["selected_need_titles_json"])
    return IdeaRun(
        run_id=row["run_id"],
        gap_run_id=row["gap_run_id"],
        selected_need_titles=titles,
        timestamp=datetime.fromisoformat(row["timestamp"]).replace(tzinfo=UTC),
        proposals=proposals,
        job_id=row["job_id"] or "",
    )
