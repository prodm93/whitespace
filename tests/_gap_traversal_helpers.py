"""Three real gap identifiers, a critic and a writer on scripted models and a small graph."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from _gap_council_helpers import ScoreDedup
from _small_graph import SmallGraph, cooling_graph

from whitespace.agents._community_claims import DescriptionPolicy
from whitespace.agents._community_context import prepare_communities
from whitespace.agents._community_records import Communities, NoCommunities, Reason
from whitespace.agents._community_store import CommunityStore, CouncilScope
from whitespace.agents._council_explorer import CouncilExplorer
from whitespace.agents.council.gap_critic import GapCritic
from whitespace.agents.council.gap_identifier import GapIdentifier
from whitespace.agents.council.gap_synthesiser import GapSynthesiser
from whitespace.config import Config
from whitespace.domain import IngestResult
from whitespace.orchestration._gap_council_state import GapCouncilState
from whitespace.orchestration._research_stage import ResearchStage, RunMemory
from whitespace.orchestration.gap_council_graph import GapCouncilGraph
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.schemas.research import RawFinding

ROLES = ("gap_identifier_1", "gap_identifier_2", "gap_identifier_3")
FINDING = RawFinding(
    title="Kiln heat",
    content="Kilns vent their heat.",
    source_type="web",
    source_name="s1",
    query="kiln",
    found_at=datetime(2026, 7, 1, tzinfo=UTC),
)

Turn = Callable[[str, int, str], Any]


def use(*calls: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    """An answer that calls tools."""
    named = [{"id": f"t{n}", "name": c[0], "arguments": c[1]} for n, c in enumerate(calls)]
    return {"content": "", "tool_calls": named}


def say(text: str) -> dict[str, Any]:
    return {"content": text, "tool_calls": []}


def gap(title: str, *evidence: str) -> dict[str, Any]:
    return {"title": title, "description": f"{title} matters.", "evidence": list(evidence)}


def search_once(_role: str, turn: int, _last: str) -> dict[str, Any]:
    return use(("search_graph", {"query": "heat"})) if turn == 1 else say("I saw heat limits.")


def cite_first(role: str, prompt: str) -> list[dict[str, Any]]:
    """One gap that cites the first graph record that the member was shown."""
    found = re.search(r"\[(G\d\.\d+)\]", prompt)
    return [gap(f"Gap of {role[-1]}", f"[{found.group(1)}]" if found else "[F1]")]


def verdict(candidate_id: str, **values: Any) -> dict[str, Any]:
    empty = {"objections": None, "feedback_for_originator": None, "developed_description": None}
    scores = dict.fromkeys(GapCritic.score_keys, 8)
    base = {"candidate_id": candidate_id, "verdict": "keep", "scores": scores, **empty}
    return {**base, "merge_with": [], "merged_description": None, **values}


@dataclass
class CouncilModels:
    """The models of a whole council; it records each request by the name of its answer format."""

    turn: Turn = search_once
    conclude: Callable[[str, str], list[dict[str, Any]]] = cite_first
    judge: Callable[[int], list[dict[str, Any]]] = lambda _round: []
    provenance: list[str] = field(default_factory=list)
    need_texts: dict[str, str] = field(default_factory=dict)
    sources: list[str] = field(default_factory=list)
    revised: list[dict[str, Any]] = field(default_factory=list)
    added: list[dict[str, Any]] = field(default_factory=list)
    calls: list[tuple[str, str, list[dict[str, Any]]]] = field(default_factory=list)

    async def call(
        self,
        *,
        role: str,
        messages: list[dict[str, Any]],
        tools: Any = None,
        response_format: Mapping[str, Any] | None = None,
        **_kw: Any,
    ) -> dict[str, Any]:
        kind = "explore" if tools else (response_format or {}).get("json_schema", {}).get("name")
        self.calls.append((role, kind or "queries", list(messages)))
        prompt = str(messages[-1]["content"])
        if tools:
            return self._checked(self.turn(role, len(self.of("explore", role)), prompt))
        answers: dict[str | None, Callable[[], Any]] = {
            None: lambda: {"queries": [f"kiln {role[-1]}"]},
            "CandidateGaps": lambda: {"gaps": self.conclude(role, prompt)},
            "RefinedCandidateGaps": lambda: {
                "gaps": [],
                "new_gaps": self.added,
                "follow_up_queries": [],
            },
            "RevisedCandidateGaps": lambda: {"gaps": self.revised},
            "GapCriticReport": lambda: {
                "assessments": self.judge(len(self.of("GapCriticReport"))),
                "ranking": [],
            },
            "UnmetNeeds": lambda: {"needs": [self._need()]},
        }
        return {"model_id": f"{role}-model", "content": json.dumps(answers[kind]())}

    def of(self, kind: str, role: str | None = None) -> list[list[dict[str, Any]]]:
        """The messages of each request of one kind, for one role or for all."""
        return [m for r, k, m in self.calls if k == kind and role in (None, r)]

    def asked(self, kind: str, role: str | None = None) -> str:
        """The last user message of the only or the last request of one kind."""
        return str(self.of(kind, role)[-1][1]["content"])

    def _need(self) -> dict[str, Any]:
        texts = dict.fromkeys(("title", "description", "current_state", "why_unmet"), "t")
        return {
            **texts,
            **self.need_texts,
            "matching_skills": [],
            "provenance": self.provenance,
            "source_candidate_ids": self.sources,
        }

    @staticmethod
    def _checked(answer: Any) -> dict[str, Any]:
        if isinstance(answer, BaseException):
            raise answer
        return dict(answer)


class Explorer(CouncilExplorer):
    """Groups linked entities in this process, and records each preparation."""

    def __init__(self, graph: SmallGraph, models: CouncilModels, missing: Reason | None) -> None:
        config = Config(_env_file=None, graphiti_namespace="u1")  # type: ignore[call-arg]
        super().__init__(config, graph.tools(), models, DescriptionPolicy())  # type: ignore[arg-type]
        self._missing = missing
        self.prepared: list[CouncilScope] = []

    async def prepare(
        self, scope: CouncilScope, store: CommunityStore, *, seconds: float = 75.0
    ) -> Communities:
        self.prepared.append(scope)
        if self._missing is not None:
            return NoCommunities(self._missing)
        return await prepare_communities(self._tools, scope, store, seconds=seconds, group=linked)


async def linked(neighbours: Mapping[str, Mapping[str, int]], _seconds: float) -> Any:
    groups, seen = [], set[str]()
    for start in sorted(neighbours):
        members, waiting = set[str](), {start} - seen
        while waiting:
            members |= waiting
            waiting = {n for m in waiting for n in neighbours[m]} - members
        seen |= members
        groups += [tuple(sorted(members))] if members else []
    return tuple(groups)


@dataclass
class Traversal:
    models: CouncilModels
    explorer: Explorer
    council: GapCouncilGraph
    research: MagicMock
    initial: GapCouncilState


def traversal(
    models: CouncilModels | None = None,
    graph: SmallGraph | None = None,
    *,
    missing: Reason | None = None,
    domain: str = "energy storage",
) -> Traversal:
    models = models or CouncilModels()
    config = Config(_env_file=None, graphiti_namespace="u1")  # type: ignore[call-arg]
    explorer = Explorer(graph or cooling_graph(), models, missing)
    research = MagicMock(spec=ResearchStage)
    research.research = AsyncMock(return_value=[FINDING])
    research.infer_ontology = AsyncMock(return_value=OntologyDefinition())
    research.ingest = AsyncMock(return_value=IngestResult(documents_processed=1))
    research.gate_pool = AsyncMock(side_effect=lambda pool, *_a: (pool, {}))
    research.evaluate_gate = AsyncMock(side_effect=lambda pool, *_a: (pool, {}, []))
    research.deduplicator = ScoreDedup()
    council = GapCouncilGraph(
        [GapIdentifier(config, models, role) for role in ROLES],  # type: ignore[arg-type]
        GapCritic(config, models),  # type: ignore[arg-type]
        GapSynthesiser(config, models),  # type: ignore[arg-type]
        research,
        explorer=explorer,
    )
    initial: GapCouncilState = {
        "domain": domain,
        "profile": ProfessionalProfile(),
        "doc_paths": [],
        "keep_findings": False,
        "run_id": "run-1",
        "run_memory": RunMemory(memory="Earlier gap: sealing", neighbours="Nearby: ceramics"),
        "revision_round": 0,
    }
    return Traversal(models, explorer, council, research, initial)
