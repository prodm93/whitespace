"""SaaS ideation searches for every selected need once, whatever interrupts it."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import pytest
from _durable_fakes import FakeDurableContext
from _ideation_retrieval_fakes import ScriptedGraph
from _saas_bucket_fakes import FakeBucket, install_bucket
from _saas_helpers import FakePipeline, FakeStore, _profile, install_runtime

from whitespace.agents._ideation_evidence import fold, nothing_searched
from whitespace.agents._ideation_results import BriefResult
from whitespace.schemas.gap import UnmetNeed

_FOLDER = "stage-state/u1/job-1/retrieval/v1/ideation/0-0/"


class Run:
    """One job's ideation calls over a bucket and a scripted graph."""

    def __init__(self, bucket: FakeBucket, pipeline: FakePipeline) -> None:
        self.bucket = bucket
        self.stages = pipeline.ideation_stages

    @property
    def graph(self) -> ScriptedGraph:
        return self.stages.graph

    def ideate(
        self,
        context: FakeDurableContext,
        needs: list[UnmetNeed],
        call: str = "0-0",
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from _ideation_step import _handle_ideation

        titles = [n.title for n in needs]
        session = {
            "profile": _profile().model_dump(),
            "needs": [n.model_dump() for n in needs],
            "user_selected_titles": titles,
            "gap_run_id": "gap-7",
            **(extra or {}),
        }
        _handle_ideation(session, context, {"selected_titles": titles}, "job-1", False, call)
        return session

    def halves(self) -> list[str]:
        return [kind for kind, _ in self.stages.calls]

    def saved(self, part: str) -> list[str]:
        """The saved objects of the first call whose name starts with ``part``."""
        names = [k.rsplit("/", 1)[1] for k in self.bucket.objects if k.startswith(_FOLDER)]
        return sorted(name for name in names if name.startswith(part))

    def change(self, part: str, change: Callable[[dict[str, Any]], Any]) -> None:
        (key,) = [k for k in self.bucket.objects if k.startswith(_FOLDER) and f"/{part}" in k]
        value = json.loads(self.bucket.objects[key])
        change(value)
        self.bucket.objects[key] = json.dumps(value).encode()


@pytest.fixture()
def run(monkeypatch: Any, request: Any) -> Run:
    import _runtime

    pipeline, bucket = FakePipeline(), FakeBucket()
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    install_bucket(monkeypatch, bucket)
    _runtime.run(_runtime.open_run("u1"))
    return Run(bucket, pipeline)


def _needs(count: int) -> list[UnmetNeed]:
    return [
        UnmetNeed(title=f"need-{n:02d}.", description="", current_state="", why_unmet="")
        for n in range(count)
    ]


def _do(coroutine: Any) -> Any:
    import _runtime

    return _runtime.run(coroutine)


def _select(needs: list[UnmetNeed]) -> dict[str, Any]:
    from _ideation_retrieval_step import _ideation_select_action

    titles = [n.title for n in needs]
    session = {
        "profile": _profile().model_dump(),
        "needs": [n.model_dump() for n in needs],
        "user_selected_titles": titles,
    }
    args = {"selected_titles": titles}
    return dict(_do(_ideation_select_action("job-1", "0-0", session, args, False)))


async def _slice(before: dict[str, Any] | None = None, seconds: float = 200.0) -> dict[str, Any]:
    from _deadline import Deadline
    from _ideation_retrieval_step import _ideation_retrieve_action

    return dict(await _ideation_retrieve_action("job-1", "0-0", before, Deadline(seconds)))


def test_two_writers_of_one_batch_agree_on_its_evidence(run: Run) -> None:
    _select(_needs(3))
    calls = iter(range(100))

    async def before(_query: str) -> None:
        if next(calls) % 2:
            raise TimeoutError

    run.graph.before = before

    async def both() -> list[Any]:
        return list(await asyncio.gather(_slice(), _slice()))

    first, second = _do(both())

    assert first == second == {"done": True, "saved": False, "next": 3, "range": 0}
    assert run.saved("range") == ["range-0.json"]
    assert len(run.saved("result")) == 3


def test_every_writer_gets_the_first_saved_result_and_batch(run: Run) -> None:
    from _ideation_progress import load_progress_of

    _select(_needs(1))

    async def write(status: str) -> tuple[Any, Any]:
        progress = await load_progress_of("job-1", "0-0")
        plan = progress.input.plan
        result = BriefResult(brief=plan.briefs[0].identity, status=status)  # type: ignore[arg-type]
        batch = fold(plan, nothing_searched(plan), result)
        return await progress.save_result(0, result), await progress.commit(0, batch)

    first, second = _do(write("failed")), _do(write("empty"))

    assert first == second
    assert first[0].status == "failed"
