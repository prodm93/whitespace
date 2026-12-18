"""An in-memory graph shared by a fake Graphiti client and a fake episode tool."""

from __future__ import annotations

import uuid
from asyncio import sleep as real_sleep
from dataclasses import dataclass, field
from typing import Any

from graphiti_core.errors import NodeNotFoundError

from whitespace.agents._graph_items import parse_item_tag
from whitespace.agents.graph_agent import GraphAgent
from whitespace.config import Config
from whitespace.schemas.patent import NormalisedDocument
from whitespace.tools.document_loader import DocumentLoader
from whitespace.tools.graph.episodes import TaggedEpisode


@dataclass
class Graph:
    """Episodes by uuid: their name and whether they have a ``MENTIONS`` edge."""

    episodes: dict[str, dict[str, Any]] = field(default_factory=dict)

    def write(self, name: str, linked: bool, *, episode_uuid: str | None = None) -> str:
        key = episode_uuid or uuid.uuid4().hex
        self.episodes[key] = {"name": name, "linked": linked}
        return key

    def names(self) -> list[str]:
        return [episode["name"] for episode in self.episodes.values()]

    def holding(self, text: str) -> list[str]:
        return [name for name in self.names() if text in name]


class FakeEpisodes:
    """The episode tool over the shared graph. ``delay`` slows ``tagged``; ``error`` breaks it."""

    def __init__(self, graph: Graph) -> None:
        self.graph = graph
        self.delay = 0.0
        self.error: Exception | None = None
        self.fail_once: Exception | None = None

    async def tagged(self, group_id: str, tags: list[str]) -> list[TaggedEpisode]:
        if self.delay:
            await real_sleep(self.delay)
        if self.error is not None:
            raise self.error
        if self.fail_once is not None:
            error, self.fail_once = self.fail_once, None
            raise error
        found: list[TaggedEpisode] = []
        for key, episode in self.graph.episodes.items():
            name = episode["name"]
            if any(name.endswith(f" #ws:{t}") or f" #ws:{t}:" in name for t in tags):
                found.append(
                    {
                        "uuid": key,
                        "name": name,
                        "linked": episode["linked"],
                        "confirmed": episode.get("confirmed", False),
                    }
                )
        return found

    def _attempts(self, run_tags: list[str]) -> dict[str, str]:
        return {
            key: parsed[1]
            for key, ep in self.graph.episodes.items()
            if (parsed := parse_item_tag(ep["name"])) and parsed[0] in run_tags and parsed[1]
        }

    async def delete_unlinked(self, group_id: str, uuids: list[str], run_tags: list[str]) -> int:
        attempts = self._attempts(run_tags)
        protected = {
            attempts[key]
            for key, ep in self.graph.episodes.items()
            if key in attempts and (key not in uuids or ep["linked"] or ep.get("confirmed"))
        }
        gone = [key for key in uuids if key in attempts and attempts[key] not in protected]
        for key in gone:
            del self.graph.episodes[key]
        return len(gone)

    async def delete_episodes(self, group_id: str, uuids: list[str], run_tags: list[str]) -> int:
        attempts = self._attempts(run_tags)
        completed = {attempts[k] for k in uuids if k in attempts}
        for key, attempt in attempts.items():
            if attempt in completed:
                self.graph.episodes[key]["confirmed"] = True
        gone = [k for k in uuids if k in self.graph.episodes]
        for key in gone:
            del self.graph.episodes[key]
        return len(gone)


class FakeGraphiti:
    """``add_episode`` writes one linked episode in one move. ``add_episode_bulk`` writes bare
    nodes, then links them all. ``faults`` holds what the next calls do, in turn:
    ``"before"`` (raise before any write), ``"after"`` (write, then raise), ``"slow"``
    (sleep past any box), ``"hang"`` (write, then sleep past any box), ``"first"`` (bulk:
    bare nodes, then raise)."""

    def __init__(self, graph: Graph) -> None:
        self.graphiti = self
        self.graph = graph
        self.faults: list[str | None] = []
        self.single_names: list[str] = []
        self.bulk_names: list[list[str]] = []
        self.bad_names: set[str] = set()

    def _fault(self) -> str | None:
        return self.faults.pop(0) if self.faults else None

    async def add_episode(self, **kwargs: Any) -> None:
        supplied_uuid = kwargs.get("uuid")
        if supplied_uuid is not None and supplied_uuid not in self.graph.episodes:
            raise NodeNotFoundError(str(supplied_uuid))
        name = kwargs["name"]
        self.single_names.append(name)
        fault = self._fault()
        if fault == "slow":
            await real_sleep(10)
        if fault == "before" or any(bad in name for bad in self.bad_names):
            raise ConnectionError("lost before the write")
        self.graph.write(name, linked=True, episode_uuid=supplied_uuid)
        if fault == "after":
            raise ConnectionError("lost after the write")
        if fault == "hang":
            await real_sleep(10)

    async def add_episode_bulk(self, bulk_episodes: list[Any], **_kwargs: Any) -> None:
        for ep in bulk_episodes:
            supplied_uuid = getattr(ep, "uuid", None)
            if supplied_uuid is not None and supplied_uuid not in self.graph.episodes:
                raise NodeNotFoundError(str(supplied_uuid))
        names = [episode.name for episode in bulk_episodes]
        self.bulk_names.append(names)
        fault = self._fault()
        if any(bad in name for bad in self.bad_names for name in names):
            raise ValueError("one bad item")
        keys = [
            self.graph.write(ep.name, linked=False, episode_uuid=getattr(ep, "uuid", None))
            for ep in bulk_episodes
        ]
        if fault == "first":
            raise ConnectionError("cut after the first write")
        for key in keys:
            self.graph.episodes[key]["linked"] = True
        if fault == "after":
            raise ConnectionError("cut after the second write")


def documents(count: int) -> list[NormalisedDocument]:
    return [
        NormalisedDocument(
            title=f"Finding {i}", content=f"text {i}", source_type="web", source_name=f"s{i}"
        )
        for i in range(count)
    ]


def agent(
    graph: Graph,
    *,
    bulk: int = 0,
    item_seconds: float = 600.0,
    recovery_seconds: float = 20.0,
    grace: float = 15.0,
) -> tuple[GraphAgent, FakeGraphiti, FakeEpisodes]:
    config = Config(  # type: ignore[call-arg]
        _env_file=None,
        openrouter_api_key="",
        graph_build_bulk_size=bulk,
        graph_item_seconds=item_seconds,
    )
    graphiti, episodes = FakeGraphiti(graph), FakeEpisodes(graph)
    built = GraphAgent(
        config,
        graphiti,  # type: ignore[arg-type]
        DocumentLoader(),
        episodes,  # type: ignore[arg-type]
        recovery_seconds=recovery_seconds,
        grace=grace,
    )
    return built, graphiti, episodes
