"""The first graph search for each selected need, observed through the coordinator."""

from __future__ import annotations

import asyncio
import math
import time
from typing import Any

import pytest
from _council_read_fakes import edge_row, graph_tools
from _ideation_evidence_helpers import need
from _ideation_retrieval_fakes import OWNER, ScriptedGraph, edge

from whitespace.agents._ideation_evidence import EvidenceSoFar, fold, nothing_searched
from whitespace.agents._ideation_results import BriefResult
from whitespace.agents._ideation_retrieval import IdeationRetrieval, MemoryProgress
from whitespace.retrieval_errors import (
    CheckpointIntegrityError,
    CouncilReadError,
    RetrievalFatalError,
    RetrievalOwnershipError,
)
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.profile import ProfessionalProfile

_PROFILE = ProfessionalProfile(hard_skills=["Calibration"])


async def _text(graph: ScriptedGraph, *needs: UnmetNeed, **limits: Any) -> str:
    retrieval = graph.retrieval(**limits)
    return retrieval.assemble(await retrieval.collect(list(needs), _PROFILE), "").text


def _needs(count: int) -> list[UnmetNeed]:
    return [need(f"need-{n:02d}.") for n in range(count)]


async def test_two_gaps_about_one_sensor_are_searched_by_their_own_limitations() -> None:
    graph = ScriptedGraph({"exercise": [edge("lag")], "wet": [edge("glue")]})

    text = await _text(
        graph,
        need("Sensor", why_unmet="Lag during exercise", matching_skills=["calibration", "Law"]),
        need("Sensor", why_unmet="Fails when wet"),
    )

    assert sorted(graph.queries) == [
        "Sensor Fails when wet",
        "Sensor Lag during exercise calibration",
    ]
    assert graph.owners == {OWNER}
    assert "- Facts found: 1-2" in text
    assert '"fact lag"' in text and '"fact glue"' in text


async def test_the_search_reaches_graphiti_with_the_text_of_the_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def names(_query: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        return [{"uuid": i, "name": i} for i in params["uuids"]]

    tools = graph_tools(monkeypatch, [edge_row(1)], answer=names)
    retrieval = IdeationRetrieval(tools, OWNER)

    ready = retrieval.assemble(await retrieval.collect([need("Sweat lag")], _PROFILE), "")

    assert '"node-1" -> "node-2" (relation "LIMITS"): "fact 1"' in ready.text


async def test_identical_gaps_are_searched_once_and_unusable_ones_never() -> None:
    graph = ScriptedGraph({"A": [edge("a")]})

    text = await _text(graph, need("A"), need(""), need("A"))

    assert graph.queries == ["A"]
    assert "- Facts found: 1, 3" in text
    assert "need has no technical text: 2" in text


async def test_no_usable_gap_makes_no_graph_call() -> None:
    graph = ScriptedGraph()

    text = await _text(graph, need(""), need(" "))

    assert not graph.queries and not graph.source_reads
    assert "need has no technical text: 1-2" in text


async def test_a_failed_a_slow_and_an_empty_search_are_told_apart() -> None:
    async def before(query: str) -> None:
        if "slow" in query:
            await asyncio.sleep(5)

    graph = ScriptedGraph(
        {"broken": CouncilReadError("x"), "late": TimeoutError(), "good": [edge("g")]},
        before=before,
    )

    text = await _text(
        graph,
        *(need(title) for title in ("broken", "slow", "nothing", "late", "good")),
        brief_seconds=0.2,
        grace=0.05,
    )

    assert "- Search failed, so nothing is known: 1" in text
    assert "- Search timed out, so nothing is known: 2, 4" in text
    assert "- No matching fact: 3" in text
    assert "- Facts found: 5" in text


async def test_a_search_without_facts_reads_nothing_more() -> None:
    graph = ScriptedGraph()

    assert "- No matching fact: 1" in await _text(graph, need("A"))

    assert len(graph.queries) == 1 and not graph.name_reads and not graph.source_reads


async def test_every_search_failing_still_gives_the_ideators_an_explicit_answer() -> None:
    graph = ScriptedGraph({"need": CouncilReadError("x")})

    assert "Search failed, so nothing is known: 1-6" in await _text(graph, *_needs(6))


@pytest.mark.parametrize("part", ["source_error", "source_delay"])
async def test_facts_are_kept_when_their_sources_cannot_be_read(part: str) -> None:
    graph = ScriptedGraph({"A": [edge("a", "e1")]})
    setattr(graph, part, 5.0 if part == "source_delay" else CouncilReadError("x"))

    text = await _text(graph, need("A"), brief_seconds=0.2, grace=0.05)

    assert '"fact a"' in text
    assert "- Facts found: 1" in text
    assert "- Some source text could not be read: 1" in text
    assert "the text could not be read" in text


async def test_a_missing_source_is_not_an_unread_one() -> None:
    graph = ScriptedGraph({"A": [edge("a", "e1", "e2")]})
    graph.unknown_sources = {"e1"}

    text = await _text(graph, need("A"))

    assert "the text is missing" in text
    assert '"text of e2"' in text
    assert "could not be read" not in text


async def test_an_endpoint_outside_the_owner_stops_the_run() -> None:
    graph = ScriptedGraph({"A": [edge("a", "e1")]})
    graph.unknown_nodes = {"a-to"}

    with pytest.raises(RetrievalOwnershipError):
        await _text(graph, need("A"))
    assert graph.source_reads == []


async def test_a_refused_graph_stops_the_run_and_the_other_searches() -> None:
    ended: list[str] = []

    async def before(query: str) -> None:
        if "need-01" in query:
            try:
                await asyncio.sleep(30)
            finally:
                ended.append(query)

    graph = ScriptedGraph({"need-00": RetrievalFatalError("no")}, before=before)

    with pytest.raises(RetrievalFatalError):
        await _text(graph, *_needs(8))

    assert ended == ["need-01."]
    assert graph.running == 0
    assert not any("need-04" in query for query in graph.queries)


async def test_two_searches_run_at_once_and_four_make_a_batch() -> None:
    graph = ScriptedGraph()
    retrieval, progress = graph.retrieval(), MemoryProgress()
    plan = retrieval.prepare(_needs(10), _PROFILE)

    evidence, ends = nothing_searched(plan), []
    while not evidence.done:
        evidence = await retrieval.search_batch(plan, evidence, progress, lambda: math.inf)
        ends.append(evidence.next)

    assert ends == [4, 8, 10]
    assert graph.most_running == 2
    assert len(graph.queries) == 10


async def test_a_search_that_ignores_its_cancellation_is_left_and_its_result_refused() -> None:
    async def before(_query: str) -> None:
        end = time.monotonic() + 0.6
        while time.monotonic() < end:
            try:
                await asyncio.sleep(end - time.monotonic())
            except asyncio.CancelledError:
                continue

    graph = ScriptedGraph({"A": [edge("a")]}, before=before)
    started = time.monotonic()

    text = await _text(graph, need("A"), brief_seconds=0.2, grace=0.05)

    assert time.monotonic() - started < 0.5
    assert "Search timed out, so nothing is known: 1" in text and "fact a" not in text


async def test_a_result_that_lands_while_the_search_is_being_stopped_is_refused() -> None:
    async def before(_query: str) -> None:
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            await asyncio.sleep(0)

    graph = ScriptedGraph({"A": [edge("a")]}, before=before)

    text = await _text(graph, need("A"), brief_seconds=0.2, grace=0.1)

    assert "Search timed out, so nothing is known: 1" in text and "fact a" not in text


async def test_nothing_starts_or_is_committed_with_under_a_second_left() -> None:
    graph = ScriptedGraph()
    retrieval, progress = graph.retrieval(), MemoryProgress()
    plan = retrieval.prepare(_needs(3), _PROFILE)
    start = nothing_searched(plan)

    assert await retrieval.search_batch(plan, start, progress, lambda: 0.9) == start
    assert graph.queries == []
    assert await progress.committed(0) is None


async def test_a_batch_that_runs_out_of_time_commits_only_what_it_finished() -> None:
    graph = ScriptedGraph()
    retrieval, progress = graph.retrieval(parallel=1), MemoryProgress()
    plan = retrieval.prepare(_needs(4), _PROFILE)

    after = await retrieval.search_batch(
        plan, nothing_searched(plan), progress, lambda: 5.0 if len(graph.queries) < 3 else 0.0
    )

    assert (after.next, after.done) == (3, False)
    assert await progress.committed(0) == after


async def test_a_saved_later_result_is_used_when_the_gap_before_it_is_filled() -> None:
    graph = ScriptedGraph()
    retrieval, progress = graph.retrieval(), MemoryProgress()
    plan = retrieval.prepare(_needs(3), _PROFILE)
    kept = BriefResult(brief=plan.briefs[2].identity, status="failed")
    await progress.save_result(2, kept)

    after = await retrieval.search_batch(plan, nothing_searched(plan), progress, lambda: 60.0)

    assert after.done
    assert sorted(graph.queries) == ["need-00.", "need-01."]
    assert [o.status for o in after.outcomes] == ["empty", "empty", "failed"]


async def test_a_committed_batch_is_returned_without_a_search() -> None:
    graph = ScriptedGraph()
    retrieval, progress = graph.retrieval(), MemoryProgress()
    plan = retrieval.prepare(_needs(2), _PROFILE)
    first = await retrieval.search_batch(plan, nothing_searched(plan), progress, lambda: 60.0)
    graph.queries.clear()

    again = await retrieval.search_batch(plan, nothing_searched(plan), progress, lambda: 60.0)

    assert again == first
    assert graph.queries == []


class _RivalProgress(MemoryProgress):
    """Another writer saves each result, and commits, just before this one does."""

    async def save_result(self, index: int, result: BriefResult) -> BriefResult:
        await super().save_result(index, BriefResult(brief=result.brief, status="failed"))
        return await super().save_result(index, result)


async def test_the_first_saved_result_wins_over_a_later_one() -> None:
    graph = ScriptedGraph({"need": [edge("late")]})
    retrieval = graph.retrieval()
    plan = retrieval.prepare(_needs(2), _PROFILE)

    after = await retrieval.search_batch(
        plan, nothing_searched(plan), _RivalProgress(), lambda: 60.0
    )

    assert [o.status for o in after.outcomes] == ["failed", "failed"]
    assert after.records == ()


class _RivalBatch(MemoryProgress):
    """Another writer commits a batch that ends one need earlier, just before this one does."""

    async def commit(self, start: int, evidence: EvidenceSoFar) -> EvidenceSoFar:
        await super().commit(start, self.rival)
        return await super().commit(start, evidence)

    rival: EvidenceSoFar


async def test_the_first_committed_batch_sets_where_the_search_goes_on() -> None:
    retrieval = ScriptedGraph().retrieval()
    plan = retrieval.prepare(_needs(3), _PROFILE)
    progress = _RivalBatch()
    failed = BriefResult(brief=plan.briefs[0].identity, status="failed")
    progress.rival = fold(plan, nothing_searched(plan), failed)

    after = await retrieval.search_batch(plan, nothing_searched(plan), progress, lambda: 60.0)

    assert after == progress.rival
    assert (after.next, after.done) == (1, False)


async def test_a_batch_ends_at_the_first_need_without_a_result() -> None:
    graph = ScriptedGraph()
    retrieval, progress = graph.retrieval(parallel=1), MemoryProgress()
    plan = retrieval.prepare(_needs(3), _PROFILE)
    await progress.save_result(2, BriefResult(brief=plan.briefs[2].identity, status="failed"))

    after = await retrieval.search_batch(
        plan, nothing_searched(plan), progress, lambda: 0.0 if graph.queries else 5.0
    )

    assert (after.next, graph.queries) == (1, ["need-00."])


async def test_progress_of_another_selection_is_refused() -> None:
    retrieval = ScriptedGraph().retrieval()
    plan = retrieval.prepare(_needs(2), _PROFILE)
    other = retrieval.prepare([need("x"), need("y")], _PROFILE)
    committed, saved = MemoryProgress(), MemoryProgress()
    await committed.commit(0, nothing_searched(other))
    await saved.save_result(0, BriefResult(brief=other.briefs[0].identity, status="empty"))

    for progress in (committed, saved):
        with pytest.raises(CheckpointIntegrityError):
            await retrieval.search_batch(plan, nothing_searched(plan), progress, lambda: 60.0)


async def test_the_evidence_does_not_depend_on_which_search_ends_first() -> None:
    async def text(slow: str) -> str:
        async def before(query: str) -> None:
            await asyncio.sleep(0.02 if slow in query else 0)

        facts: dict[str, Any] = {
            f"need-0{n}": [edge("shared", "s"), edge(f"own-{n}", "s", f"e{n}")] for n in range(4)
        }
        return await _text(ScriptedGraph(facts, before=before), *_needs(4), parallel=4)

    assert await text("need-00") == await text("need-03")


async def test_stopping_the_caller_stops_the_searches() -> None:
    stopped: list[str] = []

    async def before(query: str) -> None:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            stopped.append(query)
            raise

    task = asyncio.create_task(_text(ScriptedGraph(before=before), *_needs(4)))
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)
    assert sorted(stopped) == ["need-00.", "need-01."]


async def test_the_sources_read_for_a_need_are_shared_between_its_facts() -> None:
    facts = [edge(f"f{n}", *(f"e{n}-{i}" for i in range(6))) for n in range(20)]
    graph = ScriptedGraph({"A": list(facts)})
    retrieval = graph.retrieval()

    completed = await retrieval.collect([need("A")], _PROFILE)

    assert [sorted(ids) for ids in graph.source_reads] == [[f"e{n}-0" for n in range(8)]]
    evidence: EvidenceSoFar = completed.evidence
    assert [r.record_id for r in evidence.records] == [f"f{n}" for n in range(12)]
    assert [r.more_sources for r in evidence.records] == [5] * 8 + [6] * 4


async def test_long_text_from_the_graph_is_cut_and_marked() -> None:
    graph = ScriptedGraph({"A": [edge("a", fact="x" * 3_000)]})

    text = await _text(graph, need("A"))

    assert "[start of a longer fact]" in text
    assert "x" * 501 not in text
