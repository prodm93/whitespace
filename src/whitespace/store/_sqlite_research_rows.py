"""Raw research findings and discarded candidates in the SQLite session store."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import aiosqlite

from whitespace.schemas.research import RawFinding
from whitespace.store._identities import discard_identity, finding_identity

logger = logging.getLogger(__name__)


class SqliteResearchRowsMixin:
    _db_path: str

    async def _ensure_schema(self) -> None:
        raise NotImplementedError

    async def save_raw_findings(self, run_id: str, findings: list[RawFinding]) -> None:
        """Store findings; one whose identity is already stored for this run is skipped.

        Two findings with the same identity in one call are stored once.
        """
        if not findings:
            return
        await self._ensure_schema()
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                "SELECT finding_json FROM raw_findings WHERE run_id = ?", (run_id,)
            )
            seen = {
                finding_identity(RawFinding.model_validate_json(row[0]))
                for row in await cursor.fetchall()
            }
            rows = []
            for f in findings:
                identity = finding_identity(f)
                if identity in seen:
                    continue
                seen.add(identity)
                rows.append(
                    (
                        run_id,
                        f.found_at.isoformat(),
                        f.model_dump_json(),
                        f.domain.strip().lower() if f.domain else None,
                    )
                )
            await db.executemany(
                "INSERT INTO raw_findings (run_id, found_at, finding_json, domain)"
                " VALUES (?, ?, ?, ?)",
                rows,
            )
            await db.commit()
        logger.info("SqliteSessionStore: saved %d raw findings for run %s", len(rows), run_id)

    async def list_raw_findings(self, run_id: str | None = None) -> list[RawFinding]:
        await self._ensure_schema()
        async with aiosqlite.connect(self._db_path) as db:
            if run_id is not None:
                cursor = await db.execute(
                    "SELECT finding_json FROM raw_findings WHERE run_id = ? ORDER BY found_at DESC",
                    (run_id,),
                )
            else:
                cursor = await db.execute(
                    "SELECT finding_json FROM raw_findings ORDER BY found_at DESC"
                )
            rows = await cursor.fetchall()
        return [RawFinding.model_validate_json(row[0]) for row in rows]

    async def save_discards(
        self,
        run_id: str,
        kind: str,
        items: list[dict[str, str]],
        *,
        timestamp: datetime | None = None,
    ) -> None:
        """Store discards with their committed timestamp; already stored entries are skipped."""
        if not items:
            return
        await self._ensure_schema()
        created_at = (timestamp if timestamp is not None else datetime.now(UTC)).isoformat()
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(
                "SELECT title, description, reason FROM discards WHERE run_id = ? AND kind = ?",
                (run_id, kind),
            )
            stored = {tuple(row) for row in await cursor.fetchall()}
            rows = [
                (
                    run_id,
                    kind,
                    i.get("title", ""),
                    i.get("description", ""),
                    i.get("reason", ""),
                    i.get("domain", "").strip().lower() or None,
                    created_at,
                )
                for i in items
                if discard_identity(i) not in stored
            ]
            await db.executemany(
                "INSERT INTO discards (run_id, kind, title, description, reason, domain,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            await db.commit()
        logger.info("SqliteSessionStore: saved %d %s discards", len(rows), kind)

    async def list_discards(self, kind: str | None = None) -> list[dict[str, str]]:
        await self._ensure_schema()
        async with aiosqlite.connect(self._db_path) as db:
            db.row_factory = aiosqlite.Row
            if kind is not None:
                cursor = await db.execute(
                    "SELECT kind, title, description, reason, domain FROM discards"
                    " WHERE kind = ? ORDER BY COALESCE(created_at, '') DESC, id DESC",
                    (kind,),
                )
            else:
                cursor = await db.execute(
                    "SELECT kind, title, description, reason, domain FROM discards"
                    " ORDER BY COALESCE(created_at, '') DESC, id DESC"
                )
            rows = await cursor.fetchall()
        return [dict(row) for row in rows]
