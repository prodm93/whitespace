"""Three real ideators, a critic and a writer on scripted models and a small graph."""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from _gap_council_helpers import ScoreDedup
from _gap_traversal_helpers import Explorer, search_once
from _ideation_evidence_helpers import need
from _small_graph import SmallGraph, cooling_graph

from whitespace.agents._community_records import Reason
from whitespace.agents._ideation_evidence import PreparedIdeation
from whitespace.agents._ideation_retrieval import IdeationRetrieval
from whitespace.agents.council.idea_critic import IdeaCritic
from whitespace.agents.council.idea_ideator import IdeaIdeator
from whitespace.agents.council.idea_synthesiser import IdeaSynthesiser
from whitespace.agents.council.prior_art_agent import PriorArtAgent
from whitespace.config import Config
from whitespace.orchestration._ideation_council_state import (
    IdeationCouncilState,
    build_initial_ideation_state,
    dump_ideation_state,
    load_ideation_state,
)
from whitespace.orchestration.ideation_council_graph import IdeationCouncilGraph
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.idea import IdeationProposal
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.schemas.question import UserAnswer

ROLES = ("idea_ideator_1", "idea_ideator_2", "idea_ideator_3")
PROFILE = ProfessionalProfile(hard_skills=["Ceramics"])
NEEDS = [need("Pack cooling", why_unmet="Heat stays in the pack")]


def idea(title: str, *keys: str) -> dict[str, Any]:
    cited = f" It builds on [{', '.join(keys)}]." if keys else ""
    return {"title": title, "description": f"{title} moves heat.{cited}"}


def one_idea(role: str, _prompt: str) -> list[dict[str, Any]]:
    return [idea(f"Idea {role[-1]}")]


def cite_own(role: str, prompt: str) -> list[dict[str, Any]]:
    """One idea that cites the first record that only this ideator was shown."""
    found = re.search(rf"- \[(I{role[-1]}\.\d+)\]", prompt)
    return [idea(f"Idea {role[-1]}", *([found.group(1)] if found else []))]


def verdict(candidate_id: str, **values: Any) -> dict[str, Any]:
    empty = {"objections": None, "feedback_for_originator": None, "developed_description": None}
    scores = dict.fromkeys(IdeaCritic.score_keys, 8)
    base = {"candidate_id": candidate_id, "verdict": "keep", "scores": scores, **empty}
    return {**base, "merge_with": [], "merged_description": None, **values}


@dataclass
class IdeationModels:
    """The models of a whole council; it records each request by the name of its answer format."""

    turn: Callable[[str, int, str], Any] = search_once
    draft: Callable[[str, str], Any] = one_idea
    judge: Callable[[int], list[dict[str, Any]]] = lambda _round: []
    novelty: Callable[[str, int], list[dict[str, Any]]] = lambda _role, _round: []
    refined: list[dict[str, Any]] = field(default_factory=list)
    revised: list[dict[str, Any]] = field(default_factory=list)
    questions: list[dict[str, Any]] = field(default_factory=list)
    provenance: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    calls: list[tuple[str, str, list[dict[str, Any]]]] = field(default_factory=list)

    async def call(
        self,
        *,
        role: str,
        messages: list[dict[str, Any]],
        tools: Any = None,
        response_format: Mapping[str, Any] | None = None,
        guard: Any = None,
        **_kw: Any,
    ) -> dict[str, Any]:
        if guard is not None:
            guard.check()
        kind = "explore" if tools else (response_format or {}).get("json_schema", {}).get("name")
        if role == "generator":
            kind = "explain"
        self.calls.append((role, kind or "queries", list(messages)))
        prompt = str(messages[-1]["content"])
        if tools:
            answer = self.turn(role, len(self.of("explore", role)), prompt)
            return dict(_raised(await answer if inspect.isawaitable(answer) else answer))
        answers: dict[str | None, Callable[[], Any]] = {
            None: lambda: {"queries": ["heat pipe"]},
            "CandidateIdeas": lambda: {
                "ideas": _raised(self.draft(role, prompt)),
                "questions_for_user": self.questions,
            },
            "NoveltyDecisions": lambda: {
                "decisions": self.novelty(role, len(self.of("NoveltyDecisions", role)))
            },
            "RefinedCandidateIdeas": lambda: {"ideas": self.refined, "new_ideas": []},
            "RevisedCandidateIdeas": lambda: {"ideas": self.revised},
            "IdeaCriticReport": lambda: {
                "assessments": self.judge(len(self.of("IdeaCriticReport"))),
                "ranking": [],
            },
            "IdeationProposals": lambda: {"proposals": [self._proposal()]},
            "explain": lambda: {"name": "Heat", "summary": "Limits.", "facts": ["F1"]},
        }
        return {"model_id": f"{role}-model", "content": json.dumps(answers[kind]())}

    def of(self, kind: str, role: str | None = None) -> list[list[dict[str, Any]]]:
        """The messages of each request of one kind, for one role or for all."""
        return [m for r, k, m in self.calls if k == kind and role in (None, r)]

    def asked(self, kind: str, role: str | None = None) -> str:
        """The last user message of the last request of one kind."""
        return str(self.of(kind, role)[-1][1]["content"])

    def _proposal(self) -> dict[str, Any]:
        texts = ("title", "problem_statement", "technical_approach", "why_this_person")
        return {
            **dict.fromkeys((*texts, "differentiation_from_prior_art", "limitations"), "Text"),
            "technical_approach": "Pipes carry heat away [S.1].",
            "provenance": self.provenance,
            "source_candidate_ids": self.sources,
        }


def _raised(answer: Any) -> Any:
    if isinstance(answer, BaseException):
        raise answer
    return answer


@dataclass
class IdeationRun:
    models: IdeationModels
    graph: SmallGraph
    explorer: Explorer
    council: IdeationCouncilGraph

    async def prepare(
        self, needs: list[UnmetNeed] | None = None, negatives: str = ""
    ) -> PreparedIdeation:
        """The product's own search for each need."""
        retrieval = IdeationRetrieval(self.graph.tools(), "u1")
        return retrieval.assemble(await retrieval.collect(needs or NEEDS, PROFILE), negatives)

    async def initial(
        self, needs: list[UnmetNeed] | None = None, negatives: str = ""
    ) -> IdeationCouncilState:
        prepared = await self.prepare(needs, negatives)
        return build_initial_ideation_state(
            needs or NEEDS,
            PROFILE,
            prepared.text,
            run_id="run-1",
            gap_run_id="gap-1",
            domain="cooling",
            questions_enabled=False,
            prior_idea_texts=[],
            prepared=prepared,
        )

    async def first(
        self, needs: list[UnmetNeed] | None = None, negatives: str = ""
    ) -> IdeationCouncilState:
        return await self.council.run_first_half(await self.initial(needs, negatives))

    async def finish(
        self, state: IdeationCouncilState, answers: list[UserAnswer] | None = None
    ) -> tuple[list[IdeationProposal], list[dict[str, str]]]:
        """The second half, on the state as it is read back from JSON."""
        return await self.council.run_second_half(saved(state), answers)


def saved(state: IdeationCouncilState) -> IdeationCouncilState:
    return load_ideation_state(json.loads(json.dumps(dump_ideation_state(state))))


def ideation(
    models: IdeationModels | None = None,
    graph: SmallGraph | None = None,
    *,
    missing: Reason | None = None,
    router: Any = None,
) -> IdeationRun:
    """A council on ``models``; ``router`` takes their place for the ideators."""
    models, graph = models or IdeationModels(), graph or cooling_graph()
    config = Config(_env_file=None, graphiti_namespace="u1")  # type: ignore[call-arg]
    explorer = Explorer(graph, models, missing)  # type: ignore[arg-type]
    prior_art = MagicMock(spec=PriorArtAgent)
    prior_art.research = AsyncMock(return_value=[])
    council = IdeationCouncilGraph(
        [IdeaIdeator(config, router or models, role) for role in ROLES],
        IdeaCritic(config, models),  # type: ignore[arg-type]
        IdeaSynthesiser(config, models),  # type: ignore[arg-type]
        prior_art,
        ScoreDedup(),  # type: ignore[arg-type]
        explorer=explorer,
    )
    return IdeationRun(models, graph, explorer, council)
