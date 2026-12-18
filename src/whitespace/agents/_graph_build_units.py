"""Single-item and bulk graph build units, each guarded by a time box and recovery read."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from graphiti_core.nodes import EpisodeType
from graphiti_core.utils.bulk_utils import RawEpisode

from whitespace.agents._graph_items import (
    AttemptFence,
    GraphReadError,
    GraphRecoveryTimeout,
    clean_episodes,
    item_tag,
    new_attempt,
    parse_item_tag,
    read_run,
    tagged_name,
)
from whitespace.timebox import TimeBoxExceeded, within
from whitespace.tools.graph.episodes import GraphEpisodeTools
from whitespace.tools.retry import transient_retry

logger = logging.getLogger(__name__)


@dataclass
class Item:
    """One build item: its plain episode name, the name a failure records, and its reader."""

    name: str
    failed_name: str
    read: Callable[[], Awaitable[tuple[str, EpisodeType, str]]]


@dataclass
class Tally:
    processed: int = 0
    failed: list[str] = field(default_factory=list)
    pending: list[int] = field(default_factory=list)


WriteOne = Callable[..., Awaitable[None]]
WriteGroup = Callable[[str, list[RawEpisode], dict[str, Any]], Awaitable[None]]


@dataclass
class BuildUnits:
    """One call's build settings, with the two Graphiti writes of the graph agent."""

    write_one: WriteOne
    write_group: WriteGroup
    episodes: GraphEpisodeTools
    recovery: float
    grace: float
    group_id: str
    run_id: str
    types: dict[str, Any]
    box: float
    item_count: int

    async def _complete(self, tags: list[str]) -> set[str]:
        try:
            found = await self.episodes.tagged(self.group_id, tags)
            if len(tags) < self.item_count and any(
                parsed[1] for ep in found if (parsed := parse_item_tag(ep["name"]))
            ):
                found = await read_run(self.episodes, self.group_id, self.run_id, self.item_count)
        except Exception as error:
            raise GraphReadError(error) from error
        return await clean_episodes(
            self.episodes, self.group_id, found, self.run_id, self.item_count
        )

    async def _reconcile_late(self, tags: list[str]) -> None:
        """Delete stale or duplicate episodes left after a timed-out write commits late."""
        try:
            await self._complete(tags)
        except Exception:
            logger.warning("GraphAgent: late-commit deduplication failed for %s", tags)

    async def _recover(self, tags: list[str]) -> set[str]:
        """The one graph read after the box; its own errors come out of the call, and a read
        past its limit raises ``GraphRecoveryTimeout``."""
        try:
            return await within(self._complete(tags), self.recovery, grace=self.grace)
        except GraphReadError as error:
            raise error.error from error
        except TimeBoxExceeded as error:
            raise GraphRecoveryTimeout(
                f"The graph read after the box passed {self.recovery} seconds"
            ) from error

    async def single(self, index: int, item: Item, tally: Tally) -> None:
        tag = item_tag(self.run_id, index)
        fence = AttemptFence()
        try:
            await within(self._add_one(tag, item, fence), self.box, grace=self.grace)
        except GraphReadError as error:
            fence.timed_out = True
            raise error.error from error
        except Exception:
            fence.timed_out = True
            if tag in await self._recover([tag]):
                tally.processed += 1
                return
            tally.failed.append(item.failed_name)
            logger.exception("GraphAgent: failed to ingest %s", item.failed_name)
            return
        tally.processed += 1

    async def _add_one(self, tag: str, item: Item, fence: AttemptFence) -> None:
        if tag in await self._complete([tag]):
            return
        body, source, description = await item.read()
        tries = 0

        async def add() -> None:
            nonlocal tries
            tries += 1
            if fence.timed_out:
                return
            if tries > 1 and tag in await self._complete([tag]):
                return
            try:
                await self.write_one(
                    self.group_id,
                    name=tagged_name(item.name, tag),
                    episode_body=body,
                    source_description=description,
                    reference_time=datetime.now(UTC),
                    source=source,
                    **self.types,
                )
            except asyncio.CancelledError:
                fence.timed_out = True
                raise
            await self._complete([tag])

        policy = transient_retry(
            attempts=3, first_wait=2.0, max_wait=15.0, retry_on=(TimeoutError, ConnectionError)
        )
        try:
            await policy(add)
        finally:
            if fence.timed_out:
                await self._reconcile_late([tag])

    async def group(self, start: int, items: list[Item], tally: Tally) -> list[int]:
        """Add a group in one bulk call; return the indexes that are not complete after it."""
        tags = [item_tag(self.run_id, start + k) for k in range(len(items))]
        fence = AttemptFence()
        try:
            complete = await within(self._add_group(tags, items, fence), self.box, grace=self.grace)
        except GraphReadError as error:
            fence.timed_out = True
            raise error.error from error
        except Exception:
            fence.timed_out = True
            logger.warning("GraphAgent: bulk add from item %d failed", start, exc_info=True)
            complete = await self._recover(tags)
        pending = [start + k for k, tag in enumerate(tags) if tag not in complete]
        tally.processed += len(items) - len(pending)
        return pending

    async def _add_group(self, tags: list[str], items: list[Item], fence: AttemptFence) -> set[str]:
        complete = await self._complete(tags)
        todo = [(tag, item) for tag, item in zip(tags, items, strict=True) if tag not in complete]
        if not todo:
            return complete
        attempt = new_attempt()
        episodes = []
        for tag, item in todo:
            if fence.timed_out:
                return complete
            body, source, description = await item.read()
            episodes.append(
                RawEpisode(
                    name=tagged_name(item.name, tag, attempt),
                    content=body,
                    source_description=description,
                    source=source,
                    reference_time=datetime.now(UTC),
                )
            )
        if fence.timed_out:
            return complete
        try:
            await self.write_group(self.group_id, episodes, self.types)
            return await self._complete(tags)
        except asyncio.CancelledError:
            fence.timed_out = True
            raise
        finally:
            if fence.timed_out:
                await self._reconcile_late(tags)
