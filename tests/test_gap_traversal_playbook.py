"""What the gap identifiers are told: the domain, the skills-first start and the cues."""

from __future__ import annotations

from typing import Any

import pytest
from _gap_traversal_helpers import ROLES, CouncilModels, gap, say, search_once, traversal, use

from whitespace.agents._council_playbook import council_guidance
from whitespace.agents.council._gap_prompts import CONCLUDE_PROMPT, EXPLORE_PROMPT


async def _requests(domain: str) -> dict[tuple[str, str], list[dict[str, Any]]]:
    run = traversal(domain=domain)
    await run.council.run_first_half(run.initial)
    return {
        (kind, role): run.models.of(kind, role)[0]
        for kind in ("explore", "CandidateGaps")
        for role in ROLES
    }


async def test_only_the_domain_section_differs_between_two_domains() -> None:
    first, second = await _requests("energy storage"), await _requests("  ocean sensing\n")

    for key, messages in first.items():
        text, other = messages[1]["content"], second[key][1]["content"]
        assert text.startswith("## RESEARCH DOMAIN\n\nenergy storage\n\n## ")
        assert other == text.replace("energy storage", "ocean sensing")
        assert messages[0] == second[key][0]


async def test_a_blank_domain_has_no_section() -> None:
    for messages in (await _requests("  \n ")).values():
        assert "RESEARCH DOMAIN" not in messages[1]["content"]


async def test_the_other_inputs_reach_the_calls_they_belong_to() -> None:
    requests = await _requests("energy storage")

    for role in ROLES:
        explored = requests["explore", role][1]["content"]
        concluded = requests["CandidateGaps", role][1]["content"]
        assert "## USER PROFILE" in explored and "Earlier gap: sealing" not in explored
        assert "- [F1] [web] Kiln heat" in concluded
        assert "Earlier gap: sealing" in concluded and "Nearby: ceramics" in concluded


async def test_every_member_starts_from_the_skills_and_has_the_cues_once() -> None:
    for (kind, _role), messages in (await _requests("energy storage")).items():
        system = messages[0]["content"]
        if kind == "explore":
            assert system.startswith(EXPLORE_PROMPT)
            assert "start from the user's skills" in system
            assert "are the primary signal" in system
            assert "tools and summarise what you found." in system
            assert system.count(council_guidance()) == 1
        else:
            assert system == CONCLUDE_PROMPT
            assert "HOW TO EXPLORE" not in system


async def test_a_natural_stop_adds_the_members_summary_apart_from_the_records() -> None:
    run = traversal()

    out = await run.council.run_first_half(run.initial)

    concluded = run.models.asked("CandidateGaps", ROLES[0])
    records, _, summary = concluded.partition("which is not evidence:\n")
    assert "Thermal Interface limits Battery Pack." in records
    assert summary.startswith("I saw heat limits.")
    assert "I saw heat limits." not in out["findings_by_role"][ROLES[0]]


async def test_a_forced_stop_keeps_the_records_without_a_further_call() -> None:
    def turn(_role: str, _turn: int, _last: str) -> Any:
        return use(*[("search_graph", {"query": "heat"})] * 8)

    run = traversal(CouncilModels(turn=turn))

    await run.council.run_first_half(run.initial)

    concluded = run.models.asked("CandidateGaps", ROLES[0])
    assert len(run.models.of("explore", ROLES[0])) == 1
    assert "The member used all its calls." in concluded
    assert "Thermal Interface limits Battery Pack." in concluded
    assert "which is not evidence" not in concluded


@pytest.mark.parametrize(
    ("cited", "marked"),
    [
        (["[G1.99]"], True),
        (["[F9]", "[G2.1]"], True),
        (["[G1.1]", "[G1.99]"], False),
        (["[F1]"], False),
        (["graph: the path from electrochemistry"], False),
        ([], False),
    ],
)
async def test_a_gap_that_cites_only_invented_keys_is_marked(
    cited: list[str], marked: bool
) -> None:
    def conclude(role: str, _prompt: str) -> list[dict[str, Any]]:
        return [gap("Sealing", *cited)] if role == ROLES[0] else []

    run = traversal(CouncilModels(turn=search_once, conclude=conclude))

    out = await run.council.run_first_half(run.initial)

    assert out["candidates"][0].evidence[: len(cited)] == cited
    assert ("unsupported" in " ".join(out["candidates"][0].evidence)) is marked


async def test_a_member_without_any_result_is_told_so() -> None:
    run = traversal(CouncilModels(turn=lambda *_a: say("Nothing to look for.")))

    await run.council.run_first_half(run.initial)

    assert "The member stopped by itself." in run.models.asked("CandidateGaps", ROLES[2])
