"""The bounded copy of a graph and the process that groups it."""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from _small_graph import SmallGraph, cooling_graph
from graphiti_core.driver.operations.graph_utils import Neighbor, label_propagation
from neo4j.exceptions import AuthError, ServiceUnavailable

from whitespace.retrieval_errors import (
    CouncilReadError,
    GroupingFailed,
    ProjectionLimitError,
    RetrievalFatalError,
    RetrievalOwnershipError,
)
from whitespace.timebox import TimeBoxExceeded
from whitespace.tools.graph._group_process import group_bounded
from whitespace.tools.graph._projection import Projection, ProjectionLimits, read_projection

_AS_OF = "2026-06-01T00:00:00+00:00"
_SECONDS = 30.0


async def _read(graph: SmallGraph, **limits: int) -> Projection:
    session = SimpleNamespace(session=graph.session)
    neo4j = SimpleNamespace(driver=session, database="neo4j")
    return await read_projection(neo4j, "u1", _AS_OF, ProjectionLimits(**limits))  # type: ignore[arg-type]


def _links(*pairs: tuple[str, str], alone: str = "") -> dict[str, dict[str, int]]:
    """The neighbours for ``pairs`` of one-letter entities, plus entities without a link."""
    graph: dict[str, dict[str, int]] = {uuid: {} for uuid in alone}
    for a, b in pairs:
        for one, other in ((a, b), (b, a)):
            graph.setdefault(one, {})
            graph[one][other] = graph[one].get(other, 0) + 1
    return graph


async def test_linked_entities_are_grouped_and_a_lone_one_stays_alone() -> None:
    graph = _links(("a", "b"), ("b", "a"), ("p", "q"), ("q", "r"), ("r", "p"), alone="z")

    groups = await group_bounded(graph, _SECONDS)

    assert groups == (("a", "b"), ("p", "q", "r"), ("z",))


async def test_two_links_weigh_more_than_one() -> None:
    graph = _links(("a", "b"), ("a", "b"), ("b", "c"), ("c", "d"), ("c", "d"))

    assert await group_bounded(graph, _SECONDS) == (("a", "b"), ("c", "d"))


async def test_the_groups_are_those_of_the_installed_library() -> None:
    chance = random.Random(7)
    names = [f"n{number:03}" for number in range(120)]
    pairs = [tuple(chance.sample(names, 2)) for _ in range(260)]
    graph = _links(*pairs)  # type: ignore[arg-type]
    given = {
        uuid: [Neighbor(node_uuid=o, edge_count=n) for o, n in sorted(graph[uuid].items())]
        for uuid in sorted(graph)
    }

    groups = await group_bounded(graph, _SECONDS)

    assert len(groups) > 3
    assert groups == tuple(sorted(tuple(sorted(g)) for g in label_propagation(given)))


async def test_nothing_to_group_starts_no_process(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: object, **_kw: object) -> None:
        raise AssertionError("a process was started")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse)

    assert await group_bounded({}, _SECONDS) == ()


async def test_a_grouping_that_did_not_come_to_rest_is_refused() -> None:
    with pytest.raises(GroupingFailed) as caught:
        await group_bounded(_links(("a", "b")), _SECONDS, max_sweeps=1)

    assert caught.value.reason == "iteration_limit"


@pytest.mark.parametrize(
    "script",
    [
        "print('no json')",
        "print('{}')",
        "raise SystemExit(3)",
        """print('{"groups": [["a", "b"]], "at_rest": true}')""",
        """print('{"groups": [["a", "b", "c", "c"]], "at_rest": true}')""",
        """print('{"groups": [["a", "b", "c", "d"]], "at_rest": true}')""",
        """print('{"groups": [["a", "b", "c"]], "at_rest": true}'); raise SystemExit(1)""",
        "print('x' * 1_000_000)",
    ],
)
async def test_a_faulty_answer_is_refused(tmp_path: Path, script: str) -> None:
    worker = tmp_path / "worker.py"
    worker.write_text(script)

    with pytest.raises(GroupingFailed) as caught:
        await group_bounded(_links(("a", "b"), ("b", "c")), _SECONDS, worker=worker)

    assert caught.value.reason == "worker_failed"


_STUCK = """
import os, pathlib, signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
pathlib.Path(__file__).with_name("pid.part").write_text(str(os.getpid()))
os.replace(pathlib.Path(__file__).with_name("pid.part"), pathlib.Path(__file__).with_name("pid"))
time.sleep(60)
"""


async def _pid(folder: Path) -> int:
    while not (folder / "pid").exists():
        await asyncio.sleep(0.02)
    return int((folder / "pid").read_text())


def _runs(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_a_stuck_process_is_ended_at_the_time_limit(tmp_path: Path) -> None:
    worker = tmp_path / "worker.py"
    worker.write_text(_STUCK)
    started = time.monotonic()

    with pytest.raises(TimeBoxExceeded):
        await group_bounded(_links(("a", "b")), 6.0, worker=worker)

    assert time.monotonic() - started < 12
    assert not _runs(int((tmp_path / "pid").read_text()))


async def test_a_cancelled_council_ends_the_process(tmp_path: Path) -> None:
    worker = tmp_path / "worker.py"
    worker.write_text(_STUCK)
    work = asyncio.create_task(group_bounded(_links(("a", "b")), _SECONDS, worker=worker))
    pid = await asyncio.wait_for(_pid(tmp_path), 20)
    work.cancel()

    with pytest.raises(asyncio.CancelledError):
        await work
    for _ in range(100):
        if not _runs(pid):
            break
        await asyncio.sleep(0.05)
    assert not _runs(pid)


async def test_the_process_receives_no_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret-value")
    worker = tmp_path / "worker.py"
    worker.write_text(
        "import json, os, pathlib, sys\n"
        "seen = {'env': dict(os.environ), 'input': sys.stdin.read()}\n"
        "pathlib.Path(__file__).with_name('seen').write_text(json.dumps(seen))\n"
    )

    with pytest.raises(GroupingFailed):
        await group_bounded(_links(("a", "b")), _SECONDS, worker=worker)

    seen = json.loads((tmp_path / "seen").read_text())
    assert "OPENROUTER_API_KEY" not in seen["env"] and "PATH" not in seen["env"]
    assert json.loads(seen["input"]) == {
        "neighbours": {"a": {"b": 1}, "b": {"a": 1}},
        "max_sweeps": None,
    }


async def test_a_process_that_cannot_start_is_a_failed_grouping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def refuse(*_a: object, **_kw: object) -> None:
        raise PermissionError("not allowed here")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse)

    with pytest.raises(GroupingFailed) as caught:
        await group_bounded(_links(("a", "b")), _SECONDS)
    assert caught.value.reason == "worker_failed"


async def test_the_copy_holds_the_owners_graph_and_its_link_counts() -> None:
    graph = cooling_graph()
    graph.fact("f-more", "pack", "tim", "Battery Pack depends on Thermal Interface.")

    copy = await _read(graph)

    assert [e.uuid for e in copy.entities] == ["crack", "pack", "pack-2", "skill", "tim"]
    assert [link.uuid for link in copy.links] == ["f-far", "f-mid", "f-more", "f-near"]
    assert copy.neighbours()["tim"] == {"pack": 2, "skill": 1}
    assert copy.neighbours()["pack-2"] == {}


async def test_the_fingerprint_follows_every_change_of_the_input() -> None:
    first = (await _read(cooling_graph())).fingerprint()
    renamed = cooling_graph()
    renamed.entities[0]["name"] = "Another skill"
    reworded = cooling_graph()
    reworded.facts[0]["fact"] = "Another fact."

    changed = {(await _read(graph)).fingerprint() for graph in (renamed, reworded)}
    later = (await _read(cooling_graph())).model_copy(update={"as_of": "2026-07-01"})

    assert (await _read(cooling_graph())).fingerprint() == first
    assert len({first, later.fingerprint(), *changed}) == 4


async def test_a_graph_at_a_limit_is_read_and_one_over_is_refused() -> None:
    graph = cooling_graph()
    assert len((await _read(graph, entities=5, links=3)).links) == 3

    for limits in ({"entities": 4}, {"links": 2}):
        with pytest.raises(ProjectionLimitError):
            await _read(graph, **limits)


async def test_the_size_limit_counts_encoded_bytes() -> None:
    graph = SmallGraph()
    graph.entity("a", "é" * 100)
    size = len('{"uuid": "a", "name": ""}') + 200

    assert (await _read(graph, encoded_bytes=size)).entities[0].name == "é" * 100
    with pytest.raises(ProjectionLimitError):
        await _read(graph, encoded_bytes=size - 1)


@pytest.mark.protects("graph-calls-one-group-only")
async def test_a_link_that_leaves_the_owners_graph_is_not_grouped() -> None:
    graph = cooling_graph()
    graph.fact("f-forged", "tim", "theirs", "Forged link.")

    with pytest.raises(RetrievalOwnershipError):
        await _read(graph)


@pytest.mark.parametrize(
    ("error", "raised"),
    [(ServiceUnavailable("down"), CouncilReadError), (AuthError("no"), RetrievalFatalError)],
)
async def test_a_failed_copy_is_raised(error: Exception, raised: type[Exception]) -> None:
    graph = cooling_graph()
    graph.error = error

    with pytest.raises(raised):
        await _read(graph)


async def test_an_entity_that_came_after_the_first_read_is_a_changed_input() -> None:
    copy = await _read(cooling_graph())
    partial = copy.model_copy(update={"entities": copy.entities[:2]})

    with pytest.raises(GroupingFailed) as caught:
        partial.neighbours()
    assert caught.value.reason == "input_changed"
