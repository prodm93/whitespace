"""One job whose ideation steps run over a real council, a small graph and a bucket."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import pytest
from _durable_fakes import FakeDurableContext
from _ideation_council_helpers import NEEDS, PROFILE, IdeationModels, IdeationRun, ideation
from _saas_helpers import FakePipeline, FakeStore, install_runtime
from _saas_stage_fakes import FakeBucket, install_bucket
from _small_graph import SmallGraph

from whitespace.agents._ideation_evidence import CompletedRetrieval, PreparedIdeation
from whitespace.agents._ideation_retrieval import IdeationRetrieval
from whitespace.orchestration._ideation_stages import IdeationStages
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.profile import ProfessionalProfile


@dataclass
class Job:
    run: IdeationRun
    bucket: FakeBucket

    def ideate(
        self, context: FakeDurableContext, call: str = "0-0", *, confirmed: bool = True
    ) -> dict[str, Any]:
        """One ideation call, from the selection to the save."""
        from _ideation_step import _handle_ideation

        titles = [need.title for need in NEEDS]
        session = {
            "profile": PROFILE.model_dump(),
            "needs": [need.model_dump() for need in NEEDS],
            "user_selected_titles": titles if confirmed else [],
            "gap_run_id": "gap-7",
        }
        _handle_ideation(session, context, {"selected_titles": titles}, "job-1", False, call)
        return session

    def names(self, part: str) -> list[str]:
        return sorted(key for key in self.bucket.objects if part in key)

    def drafted(self) -> dict[str, Any]:
        """The saved first half of the only call."""
        (key,) = self.names("ideated")
        saved = json.loads(self.bucket.objects[key])
        return dict(json.loads(saved) if isinstance(saved, str) else saved)


def ideation_job(
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    models: IdeationModels,
    graph: SmallGraph | None = None,
) -> Job:
    """After the searches for the needs the graph gets one more fact, unless ``graph`` is given."""
    import _runtime

    run = ideation(models, graph)
    retrieval = IdeationRetrieval(run.graph.tools(), "u1")

    async def context_for(
        needs: list[UnmetNeed],
        profile: ProfessionalProfile,
        fresh_start: bool,
        *,
        completed: CompletedRetrieval | None = None,
    ) -> PreparedIdeation:
        assert completed is not None
        if graph is None:
            run.graph.fact("late", "crack", "tim", "Ceramic Cracking opens Thermal Interface.")
        return retrieval.assemble(completed, "")

    pipeline, bucket = FakePipeline(), FakeBucket()
    pipeline.ideation_stages = IdeationStages(  # type: ignore[assignment]
        run.council, None, context_for, retrieval=retrieval
    )
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    install_bucket(monkeypatch, bucket)
    _runtime.run(_runtime.open_run("u1"))
    return Job(run, bucket)
