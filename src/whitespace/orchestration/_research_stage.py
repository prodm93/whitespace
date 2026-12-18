"""Pre-council research stage: execute queries, dedup, store, ingest."""

from __future__ import annotations

import inspect
import logging
from dataclasses import asdict, dataclass, field
from typing import Any, TypeVar

from whitespace.agents.council.prior_art_agent import PriorArtAgent
from whitespace.domain import IngestResult
from whitespace.orchestration._prior_output_gate import gate_against_prior
from whitespace.orchestration.ingest_graph import IngestGraph
from whitespace.schemas.critique import CandidateLike
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.schemas.research import RawFinding
from whitespace.store.base import SessionStore
from whitespace.tools.dedup import SemanticDeduplicator
from whitespace.tools.normaliser import Normaliser

logger = logging.getLogger(__name__)

C = TypeVar("C", bound=CandidateLike)

_MAX_FINDINGS_CHARS = 20000


@dataclass
class RunMemory:
    """What previous runs contribute to this one: queries not to repeat,
    findings not to re-buy, prior output not to resurface."""

    prior_queries: list[str] = field(default_factory=list)
    prior_findings: list[RawFinding] = field(default_factory=list)
    memory: str = ""
    prior_texts: list[str] = field(default_factory=list)
    neighbours: str = ""

    def to_dict(self) -> dict[str, Any]:
        """JSON-compatible form for carrying the memory across a paused run."""
        data = asdict(self)
        data["prior_findings"] = [f.model_dump(mode="json") for f in self.prior_findings]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunMemory:
        findings = [RawFinding.model_validate(f) for f in data["prior_findings"]]
        return cls(**{**data, "prior_findings": findings})


def format_finding_line(index: int, finding: RawFinding) -> str:
    """One dated finding of the raw-evidence channel, keyed [F{index}]."""
    return (
        f"- [F{index}] [{finding.source_type}] {finding.title}"
        f" ({finding.published or 'n.d.'}; found {finding.found_at:%Y-%m-%d};"
        f" query: {finding.query}): {finding.content[:400]}"
    )


def format_findings(findings: list[RawFinding]) -> str:
    """Render dated findings with stable [F{i}] keys for the raw-evidence channel."""
    lines = [format_finding_line(i, f) for i, f in enumerate(findings, 1)]
    joined = "\n".join(lines)
    if not joined:
        return "(no research findings)"
    if len(joined) > _MAX_FINDINGS_CHARS:
        return joined[:_MAX_FINDINGS_CHARS] + "\n[truncated]"
    return joined


class ResearchStage:
    """Runs the research pass and the single combined graph build."""

    def __init__(
        self,
        prior_art: PriorArtAgent,
        deduplicator: SemanticDeduplicator,
        normaliser: Normaliser,
        ingest_graph: IngestGraph,
        store: SessionStore | None = None,
    ) -> None:
        self._prior_art = prior_art
        self._dedup = deduplicator
        self._normaliser = normaliser
        self._ingest = ingest_graph
        self._store = store

    @property
    def deduplicator(self) -> SemanticDeduplicator:
        return self._dedup

    async def research(
        self,
        queries: list[str],
        *,
        domain: str,
        keep_findings: bool,
        run_id: str,
        prior_queries: list[str] | None = None,
        prior_findings: list[RawFinding] | None = None,
    ) -> list[RawFinding]:
        """Execute queries, drop near-duplicates, optionally persist.

        Queries already executed in earlier runs are skipped (their
        findings arrive via ``prior_findings`` instead of being paid for
        again); only findings new to this run are persisted.
        """
        new_findings = await self.search(queries, domain=domain, prior_queries=prior_queries)
        pool = await self._dedup.dedup((prior_findings or []) + new_findings)
        await self.store_new(run_id, pool, new_findings, keep_findings=keep_findings)
        return pool

    async def search(
        self, queries: list[str], *, domain: str, prior_queries: list[str] | None = None
    ) -> list[RawFinding]:
        """Run the queries not run before, and tag each finding with the domain."""
        already_run = {q.strip().lower() for q in (prior_queries or [])}
        fresh_queries = [q for q in queries if q.strip().lower() not in already_run]
        if len(fresh_queries) < len(queries):
            logger.info(
                "ResearchStage: skipping %d already-executed queries",
                len(queries) - len(fresh_queries),
            )
        raw = await self._prior_art.research(fresh_queries)
        norm_domain = domain.strip().lower()
        return [f.model_copy(update={"domain": norm_domain}) for f in raw]

    async def store_new(
        self,
        run_id: str,
        pool: list[RawFinding],
        new_findings: list[RawFinding],
        *,
        keep_findings: bool,
    ) -> None:
        """Persist the findings of the pool that this run found, when the user opted in."""
        new_ids = {id(f) for f in new_findings}
        if keep_findings and self._store is not None:
            await self._store.save_raw_findings(run_id, [f for f in pool if id(f) in new_ids])

    async def evaluate_gate(
        self,
        pool: list[C],
        prior_texts: list[str],
        domain: str = "",
    ) -> tuple[list[C], dict[str, str], list[dict[str, str]]]:
        """Score candidates against previous runs without persisting discards."""
        kept, flags, kill_items = await gate_against_prior(self._dedup, pool, prior_texts)
        tagged = [{**item, "domain": domain} for item in kill_items]
        return kept, flags, tagged

    async def gate_pool(
        self,
        pool: list[C],
        prior_texts: list[str],
        run_id: str,
        kind: str,
        domain: str = "",
    ) -> tuple[list[C], dict[str, str]]:
        """Score candidates against previous runs' output; kill duplicates, flag near-matches.

        Returns the surviving pool and a flags dict mapping candidate IDs
        to a note for the critic when a candidate is in the grey zone.
        """
        kept, flags, kill_items = await self.evaluate_gate(pool, prior_texts, domain)
        if kill_items:
            await self.record_discards(run_id, kind, kill_items, domain)
            logger.info("ResearchStage: gated %d cross-run duplicates", len(kill_items))
        return kept, flags

    async def record_discards(
        self, run_id: str, kind: str, items: list[dict[str, str]], domain: str = ""
    ) -> None:
        if self._store is not None and items:
            await self._store.save_discards(run_id, kind, items)

    async def infer_ontology(
        self, doc_paths: list[str], findings: list[RawFinding]
    ) -> OntologyDefinition:
        """The ontology of the graph build, from the files and the findings."""
        documents = [self._normaliser.from_finding(f) for f in findings]
        return await self._ingest.infer_ontology(doc_paths, documents)

    async def ingest(
        self,
        doc_paths: list[str],
        findings: list[RawFinding],
        ontology: OntologyDefinition,
        *,
        run_id: str,
        start: int = 0,
        stop: int | None = None,
        seconds: float | None = None,
    ) -> IngestResult:
        """One graph build: user documents and research findings together."""
        documents = [self._normaliser.from_finding(f) for f in findings]
        return await self._ingest.build(
            doc_paths, documents, ontology, run_id=run_id, start=start, stop=stop, seconds=seconds
        )

    def item_names(self, doc_paths: list[str], findings: list[RawFinding]) -> list[str]:
        """The plain names of the build items, files then findings."""
        documents = [self._normaliser.from_finding(f) for f in findings]
        return self._ingest.item_names(doc_paths, documents)

    async def clean_run_duplicates(self, run_id: str, item_count: int) -> None:
        clean = getattr(self._ingest, "clean_run_duplicates", None)
        if inspect.iscoroutinefunction(clean):
            await clean(run_id, item_count)
