"""Gap and ideation stage fakes that count and shape their calls."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from _durable_fakes import FakeClock
from _ideation_retrieval_fakes import ScriptedGraph
from _saas_bucket_fakes import (
    CuttingContext as CuttingContext,
)
from _saas_bucket_fakes import (
    FakeBucket as FakeBucket,
)
from _saas_bucket_fakes import (
    install_bucket as install_bucket,
)

from whitespace.schemas.gap import UnmetNeed


@dataclass
class FakeGapStages:
    """Stages of ``items`` build items. ``pending`` maps a build start to the indexes it
    leaves; each call moves ``clock`` by ``seconds_per_call`` (or by ``build_seconds`` for a
    build). Every call's arguments are recorded in ``calls``."""

    items: int = 3
    group: int = 1
    pending: dict[int, list[int]] = field(default_factory=dict)
    clock: FakeClock | None = None
    seconds_per_call: float = 0.0
    build_seconds: float | None = None
    calls: list[tuple[str, Any]] = field(default_factory=list)
    finished: int = 0
    dedup_total: int = 1
    dedup_steps: list[int] = field(default_factory=list)
    profiles: list[Any] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)
    embed_starts: list[int] = field(default_factory=list)
    embed_fails: set[str] = field(default_factory=set)
    misses: list[tuple[str, bool]] = field(default_factory=list)
    cleaned: list[bool] = field(default_factory=list)
    explorer: Any = None

    def _tick(self, seconds: float | None = None) -> None:
        if self.clock is not None:
            self.clock.advance(self.seconds_per_call if seconds is None else seconds)

    async def prepare(self, profile: Any, domain: str, doc_paths: list[str], **kw: Any) -> Any:
        self.calls.append(("prepare", list(doc_paths)))
        self.profiles.append(profile)
        self.domains.append(domain)
        self._tick()
        return {"domain": domain, "doc_paths": doc_paths, "embed_texts": ["h1", "h2"]}

    async def embed(self, state: dict[str, Any], start: int, *, seconds: float) -> Any:
        self.calls.append(("embed", seconds))
        self.embed_starts.append(start)
        self._tick()
        texts = state["embed_texts"]
        if texts[0] in self.embed_fails:
            return {"next": 0, "done": True, "vectors": {}, "failed": True}
        vectors = {t: [1.0, 0.0] for t in texts}
        return {"next": len(texts), "done": True, "vectors": vectors, "failed": False}

    async def search(self, state: dict[str, Any], cache: Any, *, embed_misses: bool) -> Any:
        self.calls.append(("search", len(cache)))
        self.misses.append(("search", embed_misses))
        self._tick()
        return {**state, "embed_texts": ["f1"]}

    async def dedup(
        self, state: Any, progress: Any, cache: Any, *, seconds: float, semantic: bool
    ) -> Any:
        self.calls.append(("dedup", seconds))
        self.misses.append(("dedup", semantic))
        self._tick()
        start = int(progress["next"]) if progress else 0
        step = self.dedup_steps.pop(0) if self.dedup_steps else 1
        end = min(start + step, self.dedup_total)
        kept = (list(progress["kept"]) if progress else []) + list(range(start, end))
        if end < self.dedup_total:
            return {"progress": {"kept": kept, "next": end}, "done": False, "state": None}
        return {
            "progress": {"kept": kept, "next": end},
            "done": True,
            "state": {**state, "findings": kept, "items": self.items},
            "items": self.items,
            "group": self.group,
        }

    async def ontology(self, state: dict[str, Any]) -> Any:
        self.calls.append(("ontology", None))
        self._tick()
        return {**state, "ontology": {}}

    async def build(self, state: Any, start: int, stop: int, *, seconds: float | None) -> Any:
        self.calls.append(("build", (start, stop, seconds)))
        self._tick(self.build_seconds)
        pending = self.pending.get(start, []) if stop - start > 1 else []
        return {"processed": stop - start - len(pending), "failed": [], "pending": pending}

    async def clean(self, state: dict[str, Any]) -> None:
        self.calls.append(("clean", self.items))
        self._tick()

    async def identify(
        self,
        state: dict[str, Any],
        cache: Any,
        *,
        embed_misses: bool,
        cleaned: bool,
        exploration: Any,
    ) -> Any:
        self.calls.append(("identify", len(cache)))
        self.cleaned.append(cleaned)
        self.misses.append(("identify", embed_misses))
        self._tick()
        return dict(state)

    async def finish(self, state: dict[str, Any], cache: Any = None) -> Any:
        self.calls.append(("finish", len(cache) if cache is not None else None))
        self.finished += 1
        self._tick()
        need = UnmetNeed(title="Gap A", description="d", current_state="c", why_unmet="w")
        return {"needs": [need.model_dump(mode="json")], "run_id": "j", "domain": "d"}


@dataclass
class FakeIdeationStages:
    """The two ideation stages; ``first_delay`` makes the first one slow. The searches before
    them run on ``graph``, and ``evidence`` holds what each first stage was given."""

    calls: list[tuple[str, Any]] = field(default_factory=list)
    finished: int = 0
    first_delay: float = 0.0
    proposals_for: dict[str, list[str]] | None = None
    jobs: list[str] = field(default_factory=list)
    graph: ScriptedGraph = field(default_factory=ScriptedGraph)
    evidence: list[Any] = field(default_factory=list)
    explorer: Any = None

    @property
    def retrieval(self) -> Any:
        return self.graph.retrieval()

    async def first(
        self,
        selected_needs: list[Any],
        profile: Any,
        *,
        fresh_start: bool,
        completed: Any = None,
        exploration: Any = None,
    ) -> Any:
        self.evidence.append(completed)
        self.calls.append(("first", [n.title for n in selected_needs]))
        if self.first_delay:
            import asyncio

            await asyncio.sleep(self.first_delay)
        return {"selected_needs": [n.model_dump(mode="json") for n in selected_needs]}

    async def finish(
        self, state: dict[str, Any], *, run_id: str, gap_run_id: str, job_id: str
    ) -> Any:
        titles = [n["title"] for n in state["selected_needs"]]
        self.calls.append(("finish", (run_id, gap_run_id, titles)))
        self.jobs.append(job_id)
        self.finished += 1
        from whitespace.schemas.idea import IdeationProposal

        names = ["Idea X"]
        if self.proposals_for is not None:
            names = [n for t in titles for n in self.proposals_for.get(t, [])]
        proposals = [
            IdeationProposal(
                title=name,
                problem_statement="p",
                technical_approach="t",
                why_this_person="y",
                differentiation_from_prior_art="d",
                limitations="l",
            )
            for name in names
        ]
        return {"proposals": [p.model_dump(mode="json") for p in proposals]}
