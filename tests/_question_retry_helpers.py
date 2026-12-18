"""Shared pieces for retry tests of a paused question run: answers and a store that fails once."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from whitespace.schemas.question import UserAnswer
from whitespace.store.sqlite_store import SqliteSessionStore

FIRST = [UserAnswer(question_id="q-1", status="answered", answer="Pouch cells")]
OTHER = [UserAnswer(question_id="q-1", status="answered", answer="Prismatic cells")]


class FailOnce(SqliteSessionStore):
    """Raises once, on the ``nth`` call of the named method."""

    def __init__(self, db_path: Path, method: str, nth: int = 1) -> None:
        super().__init__(db_path)
        self.method, self.nth, self.calls = method, nth, 0

    def _maybe_fail(self, name: str) -> None:
        if name == self.method:
            self.calls += 1
            if self.calls == self.nth:
                raise OSError(f"{name} failed")

    async def save_gap_run(self, run: Any) -> None:
        self._maybe_fail("save_gap_run")
        await super().save_gap_run(run)

    async def save_discards(
        self, run_id: str, kind: str, items: list[dict[str, str]], *, timestamp: Any = None
    ) -> None:
        self._maybe_fail("save_discards")
        await super().save_discards(run_id, kind, items, timestamp=timestamp)

    async def delete_pending_pause(self, pause_id: str) -> None:
        self._maybe_fail("delete_pending_pause")
        await super().delete_pending_pause(pause_id)

    async def save_pending_pause(self, pause: Any) -> None:
        self._maybe_fail("save_pending_pause")
        await super().save_pending_pause(pause)


async def answer_of(store: SqliteSessionStore) -> str:
    """The stored answer to question ``q-1``."""
    return {r.question_id: r for r in await store.list_question_records()}["q-1"].answer
