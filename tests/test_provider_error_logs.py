"""A provider's error can repeat what it was sent, so its text never reaches the logs."""

from __future__ import annotations

import dataclasses
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest
from _gap_stages_helpers import World, _finding
from botocore.exceptions import ClientError
from test_model_router import make_entry

from whitespace.models.dispatch_guard import DispatchGuard
from whitespace.models.router import ModelRouter
from whitespace.orchestration._gap_dedup_slice import _vectors
from whitespace.orchestration._gap_question_stage import find_corroboration
from whitespace.schemas.gap import CandidateGap
from whitespace.store.sqlite_store import SqliteSessionStore
from whitespace.tools.retry import transient_retry

_PRIVATE = "PRIVATE-lab-notes"
_ANSWER = {"content": "done", "model_id": "model-2", "tool_calls": []}
_REQUEST = httpx.Request("POST", "https://provider.test")


def _refused() -> Exception:
    answer = httpx.Response(400, request=_REQUEST)
    return openai.BadRequestError(f"Input refused: {_PRIVATE}", response=answer, body=None)


def _throttled() -> Exception:
    refusal = {"Error": {"Code": "ThrottlingException", "Message": _PRIVATE}}
    error = ConnectionError(_PRIVATE)
    error.__cause__ = ClientError(refusal, "Converse")  # type: ignore[arg-type]
    return error


def _router(*answers: Any, retries: int = 0) -> ModelRouter:
    left = list(answers)

    async def call(*_args: Any, **_kw: Any) -> Any:
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def record(*_args: Any) -> None:
        return None

    first = dataclasses.replace(make_entry("model-1"), retries=retries)
    registry = SimpleNamespace(get_chain=lambda _role: [first, make_entry("model-2")])
    return ModelRouter(
        registry,  # type: ignore[arg-type]
        SimpleNamespace(call=call),  # type: ignore[arg-type]
        SimpleNamespace(record=record),  # type: ignore[arg-type]
    )


@pytest.fixture(autouse=True)
def _no_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    async def sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", sleep)


@pytest.mark.parametrize("role", ["gap_identifier_1", "idea_ideator_1", "generator"])
@pytest.mark.parametrize("guard", [DispatchGuard(float("inf")), None])
@pytest.mark.parametrize(
    ("error", "named"),
    [
        (_refused(), "BadRequestError 400"),
        (_throttled(), "ConnectionError ThrottlingException"),
        (ValueError(_PRIVATE), "ValueError"),
    ],
)
async def test_a_failure_before_a_good_fallback_is_named_without_its_text(
    caplog: pytest.LogCaptureFixture,
    role: str,
    guard: DispatchGuard | None,
    error: Exception,
    named: str,
) -> None:
    caplog.set_level(logging.DEBUG)

    answer = await _router(error, _ANSWER).call(role=role, messages=[], guard=guard)

    assert answer == _ANSWER
    assert _PRIVATE not in caplog.text
    assert f"model-1 failed for role={role} ({named})" in caplog.text


async def test_a_retry_is_logged_without_the_text_of_the_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)

    await _router(_throttled(), _throttled(), _ANSWER, retries=2).call(role="r", messages=[])

    assert caplog.text.count("Trying again in") == 2
    assert caplog.text.count("(ConnectionError ThrottlingException)") == 2
    assert _PRIVATE not in caplog.text


async def test_the_failure_of_every_model_can_be_logged_with_its_cause(
    caplog: pytest.LogCaptureFixture,
) -> None:
    try:
        await _router(_refused(), _throttled()).call(role="r", messages=[])
    except RuntimeError:
        logging.getLogger("whitespace").exception("The stage failed")

    assert "All models in chain for role=r failed" in caplog.text
    assert _PRIVATE not in caplog.text


async def test_every_user_of_the_retry_policy_logs_no_error_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    left = [ConnectionError(_PRIVATE)]

    async def read() -> str:
        if left:
            raise left.pop()
        return "ok"

    policy = transient_retry(attempts=2, first_wait=1.0, max_wait=8.0, retry_on=(ConnectionError,))

    assert await policy(read) == "ok"
    assert "Trying again in 1 seconds (ConnectionError)" in caplog.text
    assert _PRIVATE not in caplog.text


async def _embedding_fails(_texts: list[str]) -> list[list[float]]:
    raise _refused()


@pytest.mark.parametrize("step", ["dedup", "score", "best", "slice", "stage", "contest"])
async def test_a_failed_embedding_is_logged_with_its_place_and_without_its_text(
    caplog: pytest.LogCaptureFixture, tmp_path: Path, step: str
) -> None:
    caplog.set_level(logging.DEBUG)
    found = [_finding(1), _finding(2)]
    world = World(SqliteSessionStore(tmp_path / "s.db"), found)
    world.embedder.create_batch = _embedding_fails  # type: ignore[method-assign]
    gaps = [CandidateGap(title=title, description="d", source_model="m") for title in "ab"]

    if step == "dedup":
        assert await world.dedup.dedup(found) == found
    elif step == "score":
        assert await world.dedup.score_against(["a"], ["b"]) == [0.0]
    elif step == "best":
        assert await world.dedup.score_against_with_best(["a"], ["b"]) == [(0.0, "")]
    elif step == "slice":
        assert await _vectors(world.dedup, ["a"], None) is None
    elif step == "stage":
        stopped = await world.stages().embed({"embed_texts": ["a"]}, 0, seconds=5.0)
        assert stopped["failed"]
    else:
        assert await find_corroboration(world.dedup, gaps) is None

    assert "BadRequestError 400" in caplog.text and "_embedding_fails" in caplog.text
    assert _PRIVATE not in caplog.text
