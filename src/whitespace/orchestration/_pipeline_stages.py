"""The pipeline's analyses as stages, for a runner that saves each stage as one step."""

from __future__ import annotations

from typing import TYPE_CHECKING

from whitespace.config import Config
from whitespace.orchestration._gap_stages import GapStages
from whitespace.orchestration._ideation_stages import IdeationStages
from whitespace.orchestration.gap_council_graph import GapCouncilGraph
from whitespace.orchestration.ideation_council_graph import IdeationCouncilGraph
from whitespace.store.base import SessionStore
from whitespace.tools.dedup import SemanticDeduplicator

if TYPE_CHECKING:
    from whitespace.agents._ideation_evidence import CompletedRetrieval, PreparedIdeation
    from whitespace.agents._ideation_retrieval import IdeationRetrieval
    from whitespace.schemas.gap import UnmetNeed
    from whitespace.schemas.profile import ProfessionalProfile


class PipelineStagesMixin:
    _config: Config
    _gap_council: GapCouncilGraph
    _ideation_council: IdeationCouncilGraph
    _store: SessionStore | None
    _dedup: SemanticDeduplicator
    _ideation_retrieval: IdeationRetrieval | None

    if TYPE_CHECKING:

        async def _ideation_context(
            self,
            needs: list[UnmetNeed],
            profile: ProfessionalProfile,
            fresh_start: bool,
            *,
            completed: CompletedRetrieval | None = None,
        ) -> PreparedIdeation: ...

    @property
    def gap_stages(self) -> GapStages:
        return GapStages(
            self._gap_council,
            self._store,
            self._dedup,
            group_size=self._config.graph_build_bulk_size,
        )

    @property
    def ideation_stages(self) -> IdeationStages:
        return IdeationStages(
            self._ideation_council,
            self._store,
            self._ideation_context,
            retrieval=self._ideation_retrieval,
        )
