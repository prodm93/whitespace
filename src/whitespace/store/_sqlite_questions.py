from __future__ import annotations

import json
import logging
from typing import Any, TypeVar

import aiosqlite
from pydantic import BaseModel

from whitespace.schemas.question import QuestionRecord
from whitespace.store.base import PendingPause

logger = logging.getLogger(__name__)

_Saved = TypeVar("_Saved", bound=BaseModel)

# Rows are read as bytes, because SQLite's driver stops at text that is not UTF-8. A key of
# another type can be read but not found again, so its row is left out.
_RECORDS = (
    "SELECT CAST(question_id AS BLOB), CAST(record_json AS BLOB) FROM questions"
    " WHERE typeof(question_id) = 'text'"
)
_PAUSES = (
    "SELECT CAST(pause_id AS BLOB), CAST(pause_json AS BLOB) FROM pending_pauses"
    " WHERE typeof(pause_id) = 'text' ORDER BY created_at DESC"
)


def _read(model: type[_Saved], key_name: str, row: Any) -> _Saved | None:
    """The row's JSON as ``model``, or nothing when it is damaged. The key of the row counts,
    not the copy of it in the JSON, because updates and deletes find the row by its key."""
    try:
        return model.model_validate({**json.loads(row[1]), key_name: row[0].decode()})
    except (TypeError, ValueError):
        logger.error("A saved %s is damaged and is left out", model.__name__)
        return None


def _record(row: Any) -> QuestionRecord | None:
    return _read(QuestionRecord, "question_id", row)


class SqliteQuestionStoreMixin:
    _db_path: str

    async def _ensure_schema(self) -> None:
        raise NotImplementedError

    async def save_question_records(self, records: list[QuestionRecord]) -> None:
        if not records:
            return
        await self._ensure_schema()
        rows = [
            (record.question_id, record.created_at.isoformat(), record.model_dump_json())
            for record in records
        ]
        async with aiosqlite.connect(self._db_path) as db:
            await db.executemany(
                "INSERT OR REPLACE INTO questions"
                " (question_id, created_at, record_json) VALUES (?, ?, ?)",
                rows,
            )
            await db.commit()

    async def list_question_records(self, limit: int | None = None) -> list[QuestionRecord]:
        if limit is not None and limit <= 0:
            return []
        await self._ensure_schema()
        query = f"{_RECORDS} ORDER BY created_at DESC"
        params: tuple[int, ...] = ()
        if limit is not None:
            query += " LIMIT ?"
            params = (limit,)
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(query, params)
            rows = await cursor.fetchall()
        return [record for row in rows if (record := _record(row)) is not None]

    async def update_question_record(self, question_id: str, **fields: Any) -> None:
        await self._ensure_schema()
        async with aiosqlite.connect(self._db_path) as db:
            cursor = await db.execute(f"{_RECORDS} AND question_id = ?", (question_id,))
            row = await cursor.fetchone()
            current = None if row is None else _record(row)
            if current is None:
                return
            updated = QuestionRecord.model_validate({**current.model_dump(), **fields})
            await db.execute(
                "UPDATE questions SET created_at = ?, record_json = ? WHERE question_id = ?",
                (updated.created_at.isoformat(), updated.model_dump_json(), question_id),
            )
            await db.commit()

    async def save_pending_pause(self, pause: PendingPause) -> None:
        await self._ensure_schema()
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                "INSERT OR REPLACE INTO pending_pauses"
                " (pause_id, created_at, pause_json) VALUES (?, ?, ?)",
                (pause.pause_id, pause.created_at.isoformat(), pause.model_dump_json()),
            )
            await db.commit()

    async def get_pending_pause(self) -> PendingPause | None:
        await self._ensure_schema()
        async with aiosqlite.connect(self._db_path) as db:
            rows = await (await db.execute(_PAUSES)).fetchall()
        pauses = (_read(PendingPause, "pause_id", row) for row in rows)
        return next((pause for pause in pauses if pause is not None), None)

    async def delete_pending_pause(self, pause_id: str) -> None:
        await self._ensure_schema()
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute("DELETE FROM pending_pauses WHERE pause_id = ?", (pause_id,))
            await db.commit()
