"""Constructs and wires the pipeline's dependencies from a Config."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

from whitespace.agents.context_agent import ContextAgent
from whitespace.agents.profile_agent import ProfileAgent
from whitespace.config import Config
from whitespace.graph.graphiti_client import GraphitiClient
from whitespace.graph.neo4j_client import Neo4jClient
from whitespace.orchestration._shared_clients import SharedClients
from whitespace.orchestration.gap_council_graph import GapCouncilGraph
from whitespace.orchestration.ideation_council_graph import IdeationCouncilGraph
from whitespace.orchestration.ingest_graph import IngestGraph
from whitespace.orchestration.query_graph import QueryGraph
from whitespace.store.base import SessionStore
from whitespace.tenant import require_tenant_id

if TYPE_CHECKING:
    from whitespace.orchestration.pipeline import Pipeline

logger = logging.getLogger(__name__)


def _default_registry_path() -> Path:
    """Resolve ``model_registry.yaml`` from env, editable source tree, or working directory."""
    env_path = os.environ.get("MODEL_REGISTRY_PATH")
    if env_path:
        return Path(env_path)
    package_relative = Path(__file__).resolve().parents[3] / "model_registry.yaml"
    if package_relative.is_file():
        return package_relative
    cwd_path = Path.cwd() / "model_registry.yaml"
    if cwd_path.is_file():
        return cwd_path
    return package_relative


def build_shared(config: Config) -> SharedClients:
    """Build the clients that own a network connection. Nothing connects yet."""
    from whitespace.models.providers import ProviderFactory
    from whitespace.observability.langsmith import configure_tracing_env

    configure_tracing_env(config)
    neo4j = Neo4jClient(config)
    return SharedClients(
        neo4j=neo4j,
        graphiti=GraphitiClient(config, neo4j),
        provider_factory=ProviderFactory(config),
    )


def _build_pipeline(
    cls: type[Pipeline],
    config: Config,
    registry_path: Path | None,
    session_store: SessionStore | None,
) -> Pipeline:
    if config.mode == "saas":
        require_tenant_id(config.graphiti_namespace)
    shared = build_shared(config)
    return build_run_pipeline(cls, config, shared, registry_path, session_store, owns_shared=True)


def build_run_pipeline(
    cls: type[Pipeline],
    config: Config,
    shared: SharedClients,
    registry_path: Path | None,
    session_store: SessionStore | None,
    *,
    owns_shared: bool,
) -> Pipeline:
    """Build every per-run object on top of ``shared``; the result is bound to ``config``.

    In SaaS mode the namespace must be a valid tenant ID, so no tenant reads the
    shared namespace.
    """
    if config.mode == "saas":
        require_tenant_id(config.graphiti_namespace)
    from whitespace.agents._council_explorer import build_explorer
    from whitespace.agents._ideation_retrieval import IdeationRetrieval
    from whitespace.agents.council.gap_critic import GapCritic
    from whitespace.agents.council.gap_identifier import GapIdentifier
    from whitespace.agents.council.gap_synthesiser import GapSynthesiser
    from whitespace.agents.council.idea_critic import IdeaCritic
    from whitespace.agents.council.idea_ideator import IdeaIdeator
    from whitespace.agents.council.idea_synthesiser import IdeaSynthesiser
    from whitespace.agents.council.prior_art_agent import PriorArtAgent
    from whitespace.agents.generator_agent import GeneratorAgent
    from whitespace.agents.graph_agent import GraphAgent
    from whitespace.agents.ontology_agent import OntologyAgent
    from whitespace.agents.retrieval_planner_agent import RetrievalPlannerAgent
    from whitespace.models.registry import ModelRegistry
    from whitespace.models.router import ModelRouter
    from whitespace.observability.cost_tracker import CostTracker
    from whitespace.observability.local_metrics import LocalMetricsEmitter
    from whitespace.observability.metrics import MetricsEmitter
    from whitespace.orchestration._gap_snapshot import GapSnapshotWriter
    from whitespace.orchestration._research_stage import ResearchStage
    from whitespace.playbook import PLAYBOOK
    from whitespace.tools.dedup import SemanticDeduplicator
    from whitespace.tools.document_loader import DocumentLoader
    from whitespace.tools.graph_tools import GraphTools
    from whitespace.tools.normaliser import Normaliser
    from whitespace.tools.search.research_executor import ResearchExecutor
    from whitespace.tools.search.scholar_client import ScholarClient
    from whitespace.tools.search.uspto_client import UsptpClient
    from whitespace.tools.search.web_search import WebSearch

    if registry_path is None:
        registry_path = _default_registry_path()

    neo4j = shared.neo4j
    graphiti = shared.graphiti
    registry = ModelRegistry(registry_path)
    provider_factory = shared.provider_factory
    emitter: MetricsEmitter
    if config.mode == "saas":
        from whitespace.observability.cloudwatch_metrics import CloudWatchMetricsEmitter

        emitter = CloudWatchMetricsEmitter()
    else:
        emitter = LocalMetricsEmitter()
    router = ModelRouter(registry, provider_factory, CostTracker(emitter))
    loader = DocumentLoader()
    graph_tools = GraphTools(graphiti, neo4j)

    ontology_agent = OntologyAgent(config, router, loader)
    graph_agent = GraphAgent(config, graphiti, loader, graph_tools.episodes)
    profile_agent = ProfileAgent(config, router, loader)
    planner = RetrievalPlannerAgent(router, PLAYBOOK)
    context_agent = ContextAgent(config, graph_tools, planner)
    generator = GeneratorAgent(router)
    ingest_graph = IngestGraph(ontology_agent, graph_agent)

    executor = ResearchExecutor(
        UsptpClient(),
        ScholarClient(),
        WebSearch(exa_api_key=config.exa_api_key),
    )
    prior_art = PriorArtAgent(config, executor)
    gap_identifiers = [GapIdentifier(config, router, f"gap_identifier_{i}") for i in range(1, 4)]
    idea_ideators = [IdeaIdeator(config, router, f"idea_ideator_{i}") for i in range(1, 4)]
    dedup = SemanticDeduplicator(graphiti)
    snapshot_writer = None
    if config.mode == "byok" and config.gap_snapshot_dir:
        snapshot_writer = GapSnapshotWriter(Path(config.gap_snapshot_dir))

    question_gate = None
    if config.mode == "byok" and session_store is not None:
        from whitespace.agents.council.question_gate import QuestionGate

        question_gate = QuestionGate(config, router, dedup, session_store)
    explorer = build_explorer(config, graph_tools, router)
    gap_council = GapCouncilGraph(
        gap_identifiers,
        GapCritic(config, router),
        GapSynthesiser(config, router),
        ResearchStage(prior_art, dedup, Normaliser(), ingest_graph, store=session_store),
        question_gate=question_gate,
        snapshot_writer=snapshot_writer,
        explorer=explorer,
    )
    ideation_council = IdeationCouncilGraph(
        idea_ideators,
        IdeaCritic(config, router),
        IdeaSynthesiser(config, router),
        prior_art,
        dedup,
        question_gate=question_gate,
        explorer=explorer,
    )
    question_runs = None
    if question_gate is not None and session_store is not None:
        from whitespace.orchestration._council_halves import GapHalves, IdeationHalves
        from whitespace.orchestration._question_pause import QuestionPauseShell
        from whitespace.orchestration._question_runs import QuestionRuns

        question_runs = QuestionRuns(
            session_store,
            QuestionPauseShell(config.question_checkpoint_db_path),
            GapHalves(gap_council),
            IdeationHalves(ideation_council),
        )

    return cls(
        config=config,
        neo4j=neo4j,
        graphiti=graphiti,
        context_agent=context_agent,
        profile_agent=profile_agent,
        ingest_graph=ingest_graph,
        gap_council=gap_council,
        ideation_council=ideation_council,
        query_graph=QueryGraph(context_agent, generator),
        router=router,
        dedup=dedup,
        session_store=session_store,
        question_runs=question_runs,
        ideation_retrieval=IdeationRetrieval(graph_tools, config.graphiti_namespace),
        owns_shared=owns_shared,
    )
