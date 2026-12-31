"""Each ideator explores the graph for the selected needs before it drafts."""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from typing import Any

import pytest
from _gap_traversal_helpers import say, use
from _ideation_council_helpers import (
    NEEDS,
    ROLES,
    IdeationModels,
    cite_own,
    idea,
    ideation,
    saved,
)
from _ideation_evidence_helpers import need
from _question_proposal_helpers import proposal
from _small_graph import SmallGraph, cooling_graph
from test_ideation_halves import _asking_gate

from whitespace.agents._council_playbook import council_guidance
from whitespace.agents.council._idea_exploration import source_hints
from whitespace.agents.council._idea_prompts import _GRAPH_FRAMING, EXPLORE_PROMPT
from whitespace.orchestration._council_common import AllCouncilMembersFailedError
from whitespace.orchestration._council_sessions import local_exploration
from whitespace.retrieval_errors import RetrievalOwnershipError
from whitespace.schemas.question import UserAnswer


def _handle(kind: str, text: str) -> str:
    return re.findall(rf"{kind}_[0-9a-f]{{6}}_\d+", text)[0]


def _once(*calls: tuple[str, dict[str, Any]]) -> Any:
    return lambda _role, number, _last: use(*calls) if number == 1 else say("Done.")


async def test_each_ideator_follows_its_own_results() -> None:
    plans: dict[str, list[Any]] = {
        ROLES[0]: [
            lambda _last: ("search_episodes", {"query": "housing"}),
            lambda last: ("read_episode", {"source": _handle("source", last)}),
        ],
        ROLES[1]: [
            lambda _last: ("search_communities", {"query": "heat"}),
            lambda last: ("describe_community", {"community": _handle("community", last)}),
        ],
        ROLES[2]: [
            lambda _last: ("inspect_entity", {"entity_name": "Ceramic"}),
            lambda last: ("search_graph", {"query": "h", "center": _handle("entity", last)}),
        ],
    }

    def turn(role: str, number: int, last: str) -> Any:
        return use(plans[role][number - 1](last)) if number < 3 else say("Done.")

    run = ideation(IdeationModels(turn=turn))

    state = await run.first()

    records = state["evidence_by_role"]
    assert [[a["tool"] for a in records[role]["actions"]] for role in ROLES] == [
        ["search_episodes", "read_episode"],
        ["search_communities", "describe_community"],
        ["inspect_entity", "search_graph"],
    ]
    assert {a["status"] for r in records.values() for a in r["actions"]} == {"ok"}
    assert [s["key"] for s in records[ROLES[0]]["sources"]][:1] == ["I1.1"]
    assert len(run.models.of("explain")) == 1


async def test_a_different_result_leads_to_a_different_next_call() -> None:
    def turn(_role: str, number: int, last: str) -> Any:
        if number == 1:
            return use(("search_episodes", {"query": "housing"}))
        if number == 2 and "Housing patent" in last:
            return use(("read_episode", {"source": _handle("source", last)}))
        return say("Done.")

    bare = cooling_graph()
    bare.sources.clear()

    with_patent = await ideation(IdeationModels(turn=turn)).first()
    without = await ideation(IdeationModels(turn=turn), bare).first()

    tools = [
        [a["tool"] for a in state["evidence_by_role"][ROLES[0]]["actions"]]
        for state in (with_patent, without)
    ]
    assert tools == [["search_episodes", "read_episode"], ["search_episodes"]]


async def test_all_requests_carry_the_link_between_the_user_and_the_research() -> None:
    run = ideation()

    await run.first()

    for role in ROLES:
        explore = run.models.of("explore", role)[0]
        draft = run.models.of("CandidateIdeas", role)[0]
        assert explore[0]["content"].count(_GRAPH_FRAMING) == 1
        assert draft[0]["content"].count(_GRAPH_FRAMING) == 1
        assert explore[0]["content"] == f"{EXPLORE_PROMPT}\n\n{council_guidance(example='I1.3')}"
        assert "questions_for_user" not in explore[0]["content"]
        assert "HOW TO EXPLORE" not in draft[0]["content"]


async def test_the_selected_limitation_is_where_every_ideator_starts() -> None:
    texts = []
    for limitation in ("Lag during exercise", "Fails when wet"):
        run = ideation()
        await run.first([need("Sensor", why_unmet=limitation)])
        texts.append([run.models.of("explore", role)[0][1]["content"] for role in ROLES])
        assert len(set(texts[-1])) == 1

    (dry, *_), (wet, *_) = texts
    assert dry.replace("Lag during exercise", "Fails when wet") == wet != dry


async def test_an_ideator_may_draft_at_once() -> None:
    run = ideation(IdeationModels(turn=lambda *_a: say("")))

    state = await run.first()

    assert len(state["candidates"]) == 3
    assert "Your own summary" not in run.models.asked("CandidateIdeas")
    assert state["evidence_by_role"][ROLES[0]]["actions"] == []


async def test_the_draft_has_the_shared_facts_the_own_records_and_the_closing_words() -> None:
    run = ideation(IdeationModels(turn=_once(("search_episodes", {"query": "housing"}))))

    await run.first(negatives="\n\n## ALREADY\n\n- old idea")

    text = run.models.asked("CandidateIdeas", ROLES[1])
    order = ["Need 1\n- [S.1]", "council member I2", "A housing that no fact", "is not evidence:"]
    order += ["Done.", "## ALREADY", "## USER PROFILE"]
    places = [text.index(part) for part in order]
    assert places == sorted(places)
    assert text.count("## ALREADY") == 1
    assert "member I1" not in text and "member I3" not in text


async def test_a_fact_that_is_found_again_keeps_its_key_and_its_needs() -> None:
    run = ideation(IdeationModels(draft=lambda *_a: [idea("Pipe", "S.2")]))

    state = await run.first([*NEEDS, need("Pack cost", why_unmet="Too dear")])

    pack = state["initial_evidence"]
    assert [c.keys for c in pack.coverage] == [("S.1", "S.2", "S.3")] * 2
    member = state["evidence_by_role"][ROLES[0]]
    assert (member["records"], member["actions"][0]["keys"]) == ([], ["S.1", "S.2", "S.3"])
    text = run.models.asked("CandidateIdeas", ROLES[0])
    assert text.count("Battery Pack heat causes Ceramic Cracking.") == 1
    assert "Also found for this need: [S.1]" in text


async def _with_new_fact(models: IdeationModels) -> Any:
    """A run whose ideators find one fact that the search for the needs did not."""
    run = ideation(models)
    state = await run.initial()
    run.graph.fact("late", "crack", "tim", "Ceramic Cracking opens Thermal Interface.")
    return run, await run.council.run_first_half(state)


async def test_a_new_lead_stays_with_its_finder_and_is_given_to_no_need() -> None:
    models = IdeationModels(draft=cite_own)

    run, state = await _with_new_fact(models)

    assert [c.description for c in state["candidates"]] == [
        f"Idea {n} moves heat. It builds on [I{n}.1]." for n in (1, 2, 3)
    ]
    assert [state["evidence_by_role"][role]["cited"] for role in ROLES] == [
        [f"I{n}.1"] for n in (1, 2, 3)
    ]
    assert [c.keys for c in state["initial_evidence"].coverage] == [("S.1", "S.2", "S.3")]
    await run.finish(state)
    needs, _, members = models.asked("IdeaCriticReport").partition("### Graph records of")
    assert "Ceramic Cracking opens" not in needs
    assert [f"[I{n}.1]" in members for n in (1, 2, 3)] == [True] * 3


async def test_the_graph_is_grouped_once_and_nothing_is_read_after_the_drafts() -> None:
    run = ideation(IdeationModels(turn=_once(("search_communities", {"query": "heat"}))))

    state = await run.first()
    reads = len(run.graph.reads)
    await run.finish(state)

    assert [(s.owner, s.job, s.council, s.call) for s in run.explorer.prepared] == [
        ("u1", "run-1", "ideation", "ideation")
    ]
    assert len(run.graph.reads) == reads
    assert run.models.of("explain") == []


async def test_three_ideators_who_want_the_same_group_explained_cost_one_request() -> None:
    def turn(_role: str, number: int, last: str) -> Any:
        if number == 1:
            return use(("search_communities", {"query": "heat"}))
        if number == 2:
            return use(("describe_community", {"community": _handle("community", last)}))
        return say("Done.")

    run = ideation(IdeationModels(turn=turn))

    state = await run.first()

    assert len(run.models.of("explain")) == 1
    statuses = [state["evidence_by_role"][role]["actions"][1]["status"] for role in ROLES]
    assert statuses == ["ok"] * 3


async def test_two_runs_at_once_keep_their_own_groups_and_owner() -> None:
    first, second = ideation(), ideation()
    states = [await run.initial() for run in (first, second)]
    states[1]["run_id"] = "run-2"

    await asyncio.gather(*(first.council.run_first_half(state) for state in states))

    assert sorted(scope.job for scope in first.explorer.prepared) == ["run-1", "run-2"]


async def test_a_graph_without_groups_leaves_the_other_tools() -> None:
    calls = ("search_communities", {"query": "heat"}), ("search_graph", {"query": "heat"})
    run = ideation(IdeationModels(turn=_once(*calls)), missing="worker_failed")

    state = await run.first()

    statuses = [a["status"] for a in state["evidence_by_role"][ROLES[0]]["actions"]]
    assert statuses == ["unavailable", "ok"]


async def test_a_graph_that_goes_down_leaves_drafts_from_the_first_evidence() -> None:
    run = ideation()
    initial = await run.initial()
    run.graph.error = ConnectionError("bolt://secret")

    state = await run.council.run_first_half(initial)

    assert len(state["candidates"]) == 3
    text = run.models.asked("CandidateIdeas")
    assert "[S.1]" in text and "secret" not in text


async def test_one_failed_ideator_leaves_the_others() -> None:
    def draft(role: str, prompt: str) -> Any:
        return RuntimeError("down") if role == ROLES[1] else cite_own(role, prompt)

    state = await ideation(IdeationModels(draft=draft)).first()

    assert [c.source_role for c in state["candidates"]] == [ROLES[0], ROLES[2]]
    assert set(state["evidence_by_role"]) == {ROLES[0], ROLES[2]}


async def test_a_failure_of_every_ideator_is_an_error() -> None:
    run = ideation(IdeationModels(draft=lambda *_a: RuntimeError("down")))

    with pytest.raises(AllCouncilMembersFailedError):
        await run.first()


async def test_a_record_of_another_owner_stops_the_run() -> None:
    run = ideation()
    initial = await run.initial()
    run.graph.fact("leak", "tim", "theirs", "Secret.", group_id="u2")
    run.graph.leaks = True

    with pytest.raises(RetrievalOwnershipError):
        await run.council.run_first_half(initial)
    assert run.models.of("CandidateIdeas") == []


async def test_a_cancelled_run_ends_its_explorations() -> None:
    started, ended = asyncio.Event(), []

    async def wait() -> None:
        started.set()
        try:
            await asyncio.sleep(60)
        finally:
            ended.append(True)

    run = ideation()
    initial = await run.initial()
    run.graph.wait = wait
    work = asyncio.ensure_future(run.council.run_first_half(initial))
    await started.wait()
    work.cancel()

    with pytest.raises(asyncio.CancelledError):
        await work
    await asyncio.sleep(0.01)
    assert ended
    assert run.models.of("CandidateIdeas") == []


async def test_the_eighth_call_is_the_last_and_its_result_reaches_the_draft() -> None:
    calls = [("search_episodes", {"query": f"housing {n}"}) for n in range(9)]
    run = ideation(IdeationModels(turn=lambda *_a: use(*calls)))

    state = await run.first()

    member = state["evidence_by_role"][ROLES[0]]
    assert (len(member["actions"]), member["ended"]) == (8, "cap")
    assert "A housing that no fact covers." in run.models.asked("CandidateIdeas")
    assert "Your own summary" not in run.models.asked("CandidateIdeas")


async def test_the_records_survive_the_way_through_json() -> None:
    _, state = await _with_new_fact(IdeationModels(draft=cite_own))

    assert saved(state) == state


def test_hints_are_short_labels_without_private_text_or_old_keys() -> None:
    entries = [
        "[G1.3] Thermal Interface limits Battery Pack",
        "source: /Users/someone/secret/cv.pdf [F7]",
        "x" * 300,
        "[S.3] ## A heading",
        "a fifth",
    ]
    needs = [need("One", provenance=entries), need("Two"), need("Three", provenance=["[F2]"])]

    text = source_hints(needs)

    assert text.splitlines()[0].startswith('- Need 1: "Thermal Interface limits Battery Pack"; ')
    assert '"## A heading"' in text and "x" * 101 not in text
    assert not re.search(r"\[[GSF]|someone|fifth|Need 2|Need 3", text)
    assert source_hints([need("One")]) == "(none)"
    many = source_hints([need(str(n), provenance=["y" * 90] * 1) for n in range(200)])
    assert len(many) <= 4_000 and many.endswith("[hints for later needs left out for length]")


def test_a_graph_without_the_facts_needs_no_special_case() -> None:
    state = asyncio.run(ideation(graph=SmallGraph()).first())

    assert [c.status for c in state["initial_evidence"].coverage] == ["empty"]
    assert len(state["candidates"]) == 3


async def test_wrong_calls_are_refused_beside_good_ones_and_use_up_the_allowance() -> None:
    mixed = use(
        ("search_graph", {"query": ""}),
        ("read_episode", {"source": "source_000000_1"}),
        ("drop_everything", {}),
        ("search_graph", {"query": "heat"}),
    )
    run = ideation(IdeationModels(turn=lambda *_a: mixed))

    state = await run.first()

    member = state["evidence_by_role"][ROLES[0]]
    refused = ["invalid_action"] * 3
    assert [a["status"] for a in member["actions"]] == [*refused, "ok", *refused, "ok"]
    assert len(run.models.of("explore", ROLES[0])) == 2
    assert len(state["candidates"]) == 3


async def test_a_stage_with_little_time_left_drafts_from_the_first_evidence() -> None:
    run = ideation()
    initial = await run.initial()
    whole = await local_exploration(run.explorer, "ideation", "run-1")
    assert whole is not None

    state = await run.council.run_first_half(initial, exploration=replace(whole, work_left=24.0))

    assert run.models.of("explore") == []
    assert {e["ended"] for e in state["evidence_by_role"].values()} == {"deadline"}
    assert "[S.1]" in run.models.asked("CandidateIdeas")
    assert len(state["candidates"]) == 3


async def test_the_questions_wait_with_the_records_of_their_ideators() -> None:
    models = IdeationModels(draft=cite_own, questions=[proposal(purpose="clarify", title="")])
    run = ideation(models)
    run.council._question_gate = _asking_gate()
    initial = await run.initial()
    run.graph.fact("late", "crack", "tim", "Ceramic Cracking opens Thermal Interface.")

    state = saved(await run.council.run_first_half({**initial, "questions_enabled": True}))
    reads = len(run.graph.reads)
    models.refined = [idea("Refined", "I1.1")]
    (question,) = state["pending_questions"]
    answer = UserAnswer(question_id=question.question_id, status="answered", answer="Yes")
    await run.council.run_second_half(state, [answer])

    assert "[I1.1]" in models.asked("RefinedCandidateIdeas", ROLES[0])
    assert "Refined moves heat. It builds on [I1.1]." in models.asked("IdeaCriticReport")
    assert len(run.graph.reads) == reads
