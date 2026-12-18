"""A slow graph read after a build unit's box fails its step, which is then tried again."""

from __future__ import annotations

from typing import Any

import pytest
from _durable_fakes import FakeDurableContext
from _graph_build_fakes import Graph, agent, documents
from _runtime_helpers import record_waits
from _saas_helpers import fake_runtime

from whitespace.agents._graph_build_units import GraphRecoveryTimeout
from whitespace.schemas.ontology import OntologyDefinition


@pytest.fixture(autouse=True)
def _runtime(monkeypatch: pytest.MonkeyPatch, request: Any) -> None:
    fake_runtime(monkeypatch, request)
    record_waits(monkeypatch)


@pytest.mark.parametrize("bulk", [0, 2])
def test_a_slow_read_after_the_box_fails_the_step_and_is_not_a_stage_time_out(bulk: int) -> None:
    from _budget import run_unit

    build, graphiti, episodes = agent(
        Graph(), bulk=bulk, item_seconds=0.05, recovery_seconds=0.05, grace=0.05
    )
    episodes.delay = 5.0
    context = FakeDurableContext()

    async def action(_deadline: Any) -> dict[str, Any]:
        await build.run([], OntologyDefinition(), documents(2), run_id="r", start=0, stop=2)
        return {}

    with pytest.raises(GraphRecoveryTimeout):
        run_unit(context, "gap_build_0", action, floor=0, cap=5.0)

    assert "gap_build_0" not in context._journal
    assert context.configs["gap_build_0"].retry_strategy == ("retry", 3)
    assert graphiti.single_names == []
