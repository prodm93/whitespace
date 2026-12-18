"""Terminal BYOK stage failures propagate instead of presenting preloaded stale gaps."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from whitespace.agents._tool_loop import TerminalToolError
from whitespace.api import handlers
from whitespace.api.state import AppState
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.store.base import GapRun
from whitespace.store.sqlite_store import SqliteSessionStore

_STALE = UnmetNeed(title="stale A", description="d", current_state="c", why_unmet="w")
_PROFILE = ProfessionalProfile(hard_skills=["Python"], domain_knowledge=["energy"])


class _ScriptedRouter:
    def __init__(self, calls: list[tuple[str, dict[str, Any]]]) -> None:
        self._calls = list(calls)

    async def call(self, **_kw: Any) -> dict[str, Any]:
        if not self._calls:
            return {"content": "done", "tool_calls": []}
        name, args = self._calls.pop(0)
        return {"content": "", "tool_calls": [{"id": "c-1", "name": name, "arguments": args}]}


class _FailingPipeline:
    def __init__(self, router: Any, failing: str) -> None:
        self.router = router
        self._failing = failing

    async def pending_questions(self) -> Any:
        return None

    async def extract_profile(self, _paths: list[str]) -> ProfessionalProfile:
        if self._failing == "extract_profile":
            raise RuntimeError("profile extraction failed")
        return _PROFILE

    async def analyse_gaps(self, *_a: Any, **_kw: Any) -> list[UnmetNeed]:
        if self._failing == "analyse_gaps":
            raise RuntimeError("gap analysis crashed")
        return []

    async def analyse_gaps_with_questions(self, *_a: Any, **_kw: Any) -> list[UnmetNeed]:
        if self._failing == "analyse_gaps_with_questions":
            raise RuntimeError("question gap analysis crashed")
        return []

    async def ideate(self, *_a: Any, **_kw: Any) -> list[Any]:
        if self._failing == "ideate":
            raise RuntimeError("ideation crashed")
        return []

    async def ideate_with_questions(self, *_a: Any, **_kw: Any) -> list[Any]:
        if self._failing == "ideate_with_questions":
            raise RuntimeError("question ideation crashed")
        return []


async def _prepare_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppState:
    store = SqliteSessionStore(tmp_path / "s.db")
    await store.save_gap_run(
        GapRun(
            run_id="old-gap",
            timestamp=datetime(2026, 12, 1, tzinfo=UTC),
            needs=[_STALE],
            domain="energy",
            profile=_PROFILE,
        )
    )
    state = AppState()
    state.set_store(store)
    state.set_profile(_PROFILE)
    state.set_profile_paths(["cv.pdf"])
    state.set_pending_ingest("energy", ["cv.pdf"], False)
    monkeypatch.setattr("whitespace.api.state.app_state", state)
    return state


@pytest.mark.parametrize(
    ("tool", "args", "failing", "ask_questions", "extra"),
    [
        ("run_gap_analysis", {}, "analyse_gaps", False, {}),
        ("run_gap_analysis", {}, "analyse_gaps_with_questions", True, {}),
        ("extract_profile", {}, "extract_profile", False, {}),
        (
            "run_ideation",
            {"selected_titles": ["stale A"]},
            "ideate",
            False,
            {"selected_titles": ["stale A"]},
        ),
        (
            "run_ideation",
            {"selected_titles": ["stale A"]},
            "ideate_with_questions",
            True,
            {"selected_titles": ["stale A"]},
        ),
    ],
)
async def test_terminal_byok_stage_failure_does_not_return_stale_gaps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    args: dict[str, Any],
    failing: str,
    ask_questions: bool,
    extra: dict[str, Any],
) -> None:
    await _prepare_state(tmp_path, monkeypatch)
    pipeline = _FailingPipeline(_ScriptedRouter([(tool, args)]), failing)
    payload = {"intent": "Run", "ask_questions": ask_questions, **extra}

    with pytest.raises(TerminalToolError):
        await handlers._run_orchestrator("job-new", payload, pipeline)  # type: ignore[arg-type]
