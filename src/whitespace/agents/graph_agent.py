"""Graph agent: populates the knowledge graph through Graphiti, one item or one group at a time.

The build items are the files, then the research documents. Each item's episode name ends
with its item tag, so an item that an earlier attempt already wrote is never added again.
Per-item failures are logged and counted, so one bad item never aborts the rest.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from graphiti_core.nodes import EpisodeType
from graphiti_core.utils.bulk_utils import RawEpisode

from whitespace.agents._graph_build_units import BuildUnits, Item, Tally
from whitespace.agents._graph_episode_source import EpisodeSource
from whitespace.agents._graph_items import clean_episodes, read_run
from whitespace.config import Config
from whitespace.domain import IngestResult
from whitespace.graph.graphiti_client import GraphitiClient
from whitespace.schemas.ontology import OntologyDefinition
from whitespace.schemas.ontology_compiler import compile_ontology
from whitespace.schemas.patent import NormalisedDocument
from whitespace.tools.document_loader import DocumentLoader
from whitespace.tools.graph.episodes import GraphEpisodeTools
from whitespace.tools.normaliser import describe_finding

logger = logging.getLogger(__name__)

Reader = Callable[[], Awaitable[tuple[str, EpisodeType, str]]]


@dataclass
class _Document:
    doc: NormalisedDocument

    async def __call__(self) -> tuple[str, EpisodeType, str]:
        doc = self.doc
        return f"{doc.title}\n\n{doc.content}", EpisodeType.text, describe_finding(doc)


class GraphAgent:
    """Drives Graphiti to ingest the build items of a run and materialise the graph.

    ``graph_build_bulk_size`` 0 adds one item at a time; above 0, each group of that size
    is one bulk add. One item, or one group, runs in a box of ``graph_item_seconds`` around its
    whole procedure, graph reads included. With the caller's ``seconds``, the box is cut so
    that the box, the cancel's grace and the read after it all end within those seconds.
    """

    def __init__(
        self,
        config: Config,
        graphiti: GraphitiClient,
        loader: DocumentLoader,
        episodes: GraphEpisodeTools,
        *,
        recovery_seconds: float = 20.0,
        grace: float = 15.0,
    ) -> None:
        self._config = config
        self._graphiti = graphiti
        self._episodes = episodes
        self._recovery = recovery_seconds
        self._grace = grace
        self._source = EpisodeSource(loader)

    def item_names(
        self, doc_paths: list[str], documents: list[NormalisedDocument] | None = None
    ) -> list[str]:
        """The plain episode names of the build items, in build order."""
        return [item.name for item in self._items(doc_paths, documents or [])]

    async def run(
        self,
        doc_paths: list[str],
        ontology: OntologyDefinition,
        documents: list[NormalisedDocument] | None = None,
        *,
        run_id: str,
        start: int = 0,
        stop: int | None = None,
        seconds: float | None = None,
    ) -> IngestResult:
        """Build the items ``start`` to ``stop`` of the build order.

        With ``stop`` given, the items of a group that did not complete are returned as
        ``pending`` and not added here. With no ``stop``, each of them is added on its own
        before the call returns.
        """
        items = self._items(doc_paths, documents or [])
        if not items:
            logger.info("GraphAgent: no documents to ingest")
            return IngestResult(documents_processed=0)
        entity_types, edge_types, edge_type_map = compile_ontology(ontology)
        group_id = self._config.graphiti_namespace
        end = len(items) if stop is None else min(stop, len(items))
        logger.info(
            "GraphAgent: ingesting items %d to %d of %d into group=%s "
            "(ontology: %d entity types, %d edge types, %d mappings)",
            start,
            end,
            len(items),
            group_id,
            len(entity_types),
            len(edge_types),
            len(edge_type_map),
        )
        limit = self._config.graph_item_seconds
        overhead = self._recovery + 2 * self._grace
        box = limit if seconds is None else max(min(limit, seconds - overhead), 0.01)
        types: dict[str, Any] = {
            "entity_types": entity_types or None,
            "edge_types": edge_types or None,
            "edge_type_map": edge_type_map or None,
        }
        build = BuildUnits(
            self._write_one,
            self._write_group,
            self._episodes,
            self._recovery,
            self._grace,
            group_id,
            run_id,
            types,
            box,
            len(items),
        )
        tally = Tally()
        size = self._config.graph_build_bulk_size
        index = start
        while index < end:
            width = 1 if size <= 0 else min(size, end - index)
            if width == 1:
                await build.single(index, items[index], tally)
            else:
                pending = await build.group(index, items[index : index + width], tally)
                if stop is None:
                    for single in pending:
                        await build.single(single, items[single], tally)
                else:
                    tally.pending.extend(pending)
            index += width
        logger.info(
            "GraphAgent: ingestion complete; %d ok, %d failed, %d pending",
            tally.processed,
            len(tally.failed),
            len(tally.pending),
        )
        return IngestResult(
            documents_processed=tally.processed,
            documents_failed=len(tally.failed),
            failed_files=tally.failed,
            pending=tally.pending,
        )

    async def clean_run_duplicates(self, run_id: str, item_count: int) -> None:
        """Delete stale or duplicate episodes across every item tag of ``run_id``."""
        if item_count <= 0:
            return
        group_id = self._config.graphiti_namespace
        found = await read_run(self._episodes, group_id, run_id, item_count)
        await clean_episodes(self._episodes, group_id, found, run_id, item_count)

    async def _write_one(self, group_id: str, **episode: Any) -> None:
        await self._graphiti.graphiti.add_episode(group_id=group_id, **episode)

    async def _write_group(
        self, group_id: str, episodes: list[RawEpisode], types: dict[str, Any]
    ) -> None:
        await self._graphiti.graphiti.add_episode_bulk(episodes, group_id=group_id, **types)

    def _items(self, doc_paths: list[str], documents: list[NormalisedDocument]) -> list[Item]:
        files = [
            Item(Path(path).name, Path(path).name, _file_reader(self._source, path))
            for path in doc_paths
        ]
        found = [
            Item(doc.title or doc.source_name, doc.source_name, _Document(doc)) for doc in documents
        ]
        return files + found


def _file_reader(source: EpisodeSource, path: str) -> Reader:
    async def read() -> tuple[str, EpisodeType, str]:
        return await source.read(path)

    return read
