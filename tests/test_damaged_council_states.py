"""A real council's saved state that lost or spoiled one value never keeps the paused run."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from _gap_council_runs import initial_state, kill_x_then, real_council
from _ideation_council_helpers import ideation
from _question_runs_helpers import FakeGapHalves, QuestionsOnlyPipeline, make_record

from whitespace.agents._orchestrator_question_actions import submit_answers
from whitespace.agents._orchestrator_session import AnalysisSession
from whitespace.agents._tool_loop import TerminalToolError
from whitespace.orchestration._council_halves import GapHalves, IdeationHalves
from whitespace.orchestration._gap_council_state import dump_mid_state
from whitespace.orchestration._ideation_council_state import dump_ideation_state
from whitespace.orchestration._question_pause import QuestionPauseShell
from whitespace.orchestration._question_runs import QuestionRuns
from whitespace.schemas.question import UserAnswer
from whitespace.store.sqlite_store import SqliteSessionStore

DAMAGED = "The saved data of this run is damaged. The run cannot continue. Start a new run."
PROGRESS = DAMAGED.replace("data", "progress", 1)
RECORDS = DAMAGED.replace("data of this run is", "graph records of this run are")
INCOMPLETE = "The saved data of this run is incomplete. The run cannot continue. Start a new run."
_IDS = {"run_id", "gap_run_id"}
_MESSAGES = {"evidence_by_role": RECORDS, **dict.fromkeys(_IDS, PROGRESS)}


class _SavedHalves(FakeGapHalves):
    """Pauses with a given state, then runs a real second half on what was saved."""

    def __init__(self, real: Any, saved: dict[str, Any]) -> None:
        super().__init__([make_record("q-1")])
        self.stage, self.real, self.saved = real.stage, real, saved

    async def first(self, _state: dict[str, Any]) -> dict[str, Any]:
        return {**self.saved, "pending_questions": [self.records[0].model_dump(mode="json")]}

    async def second(self, state: dict[str, Any], answers: list[dict[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = await self.real.second(state, answers)
        return result


async def _halves(stage: str, store: SqliteSessionStore) -> tuple[Any, dict[str, Any]]:
    """The real halves of a council and the state that its first half saves."""
    if stage == "gap":
        council, _, _ = real_council(store, kill_x_then(keep_after=False))
        return GapHalves(council), dump_mid_state(await council.run_first_half(initial_state()))
    run = ideation()
    return IdeationHalves(run.council), dump_ideation_state(await run.first(negatives="Old ideas"))


async def _submit(folder: Path, real: Any, whole: dict[str, Any], saved: dict[str, Any]) -> str:
    """What the user reads after the answer to the run of ``whole``, of which ``saved`` is left;
    the pause must be gone in every case."""
    folder.mkdir(parents=True)
    store = SqliteSessionStore(folder / "s.db")
    await store.save_question_records([make_record("q-1")])
    halves: Any = _SavedHalves(real, json.loads(json.dumps(saved)))
    runs = QuestionRuns(store, QuestionPauseShell(str(folder / "cp.db")), halves, halves)
    await runs.start(halves.stage, whole["run_id"], {"gap_run_id": whole.get("gap_run_id")})
    pipeline = QuestionsOnlyPipeline(runs, store)
    answer = UserAnswer(question_id="q-1", status="answered", answer="Below 90 C")
    try:
        text = await submit_answers(pipeline, AnalysisSession(question_answers=[answer]))  # type: ignore[arg-type]
    except TerminalToolError as stopped:
        text = str(stopped)
    assert await pipeline.pending_questions() is None, text
    return text


@pytest.mark.parametrize("stage", ["gap", "ideation"])
async def test_a_whole_state_finishes(tmp_path: Path, stage: str) -> None:
    real, saved = await _halves(stage, SqliteSessionStore(tmp_path / "first.db"))

    assert " complete." in await _submit(tmp_path / "run", real, saved, saved)


@pytest.mark.parametrize(
    ("stage", "needed"),
    [
        (
            "gap",
            {
                "candidates",
                "domain",
                "findings_text",
                "keep_findings",
                "profile",
                "queries",
                "revision_round",
                "run_id",
                "run_memory",
            },
        ),
        (
            "ideation",
            {
                "candidates",
                "gap_run_id",
                "graph_context",
                "profile",
                "revision_round",
                "run_id",
                "selected_needs",
            },
        ),
    ],
)
async def test_a_lost_value_ends_the_run_or_is_not_needed(
    tmp_path: Path, stage: str, needed: set[str]
) -> None:
    real, saved = await _halves(stage, SqliteSessionStore(tmp_path / "first.db"))
    ended = set()
    for key in saved:
        rest = {name: value for name, value in saved.items() if name != key}
        text = await _submit(tmp_path / key, real, saved, rest)
        if text == (PROGRESS if key in _IDS else INCOMPLETE):
            ended.add(key)
        else:
            assert "analysis complete" in text or "Ideation complete" in text, (key, text)

    assert ended == needed


@pytest.mark.parametrize("stage", ["gap", "ideation"])
@pytest.mark.parametrize("wrong", [None, "PRIVATE", ["PRIVATE", 7], {"PRIVATE": 7}])
async def test_a_value_of_another_type_ends_the_run(
    tmp_path: Path, stage: str, wrong: object
) -> None:
    real, saved = await _halves(stage, SqliteSessionStore(tmp_path / "first.db"))
    valid = [("ontology", None), ("ontology", {"PRIVATE": 7}), ("profile", {"PRIVATE": 7})]
    for key, value in saved.items():
        same = type(value) is type(wrong) and not isinstance(value, list | dict)
        if same or (key, wrong) in valid or key == "pending_questions":
            continue
        text = await _submit(tmp_path / key, real, saved, {**saved, key: wrong})
        assert text == _MESSAGES.get(key, DAMAGED), key
