"""The identity of a graph build item and the rule that says which items the graph holds.

An item's tag is written at the end of its episode name. A single add writes the whole item
in one transaction, so an episode whose name has no attempt mark is a complete item. A bulk
add writes bare episode nodes first and everything else in one later transaction; its
episodes carry an attempt mark, and a ``MENTIONS`` edge proves completion of the whole
attempt. Cleanup records this proof before deleting a linked duplicate.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from whitespace.tools.graph.episodes import GraphEpisodeTools, TaggedEpisode


class GraphReadError(Exception):
    """A graph read of the build failed; it is never taken as "not in the graph"."""

    def __init__(self, error: Exception) -> None:
        super().__init__(str(error))
        self.error = error


class GraphRecoveryTimeout(Exception):
    """Recovery graph read passed its own limit; retried rather than treated as stage timeout."""


class GraphBuildError(RuntimeError):
    """Every item of a non-empty graph build failed to enter the knowledge graph."""


def nothing_added(items: int) -> str:
    """What the user reads when no item of a graph build could be added."""
    return (
        f"None of the {items} documents and findings could be added to the knowledge graph. "
        "Try again in a few minutes; if this happens again, report it as a fault."
    )


@dataclass
class AttemptFence:
    timed_out: bool = False


_TAG = re.compile(r" #ws:([0-9a-f]{16})(?::([0-9a-f]{8}))?$")


def item_tag(run_id: str, index: int) -> str:
    """16 hexadecimal characters, fixed by the run and the item's place in the build order."""
    return hashlib.sha256(json.dumps([run_id, index]).encode("utf-8")).hexdigest()[:16]


def new_attempt() -> str:
    """A fresh 8-character mark for one bulk add."""
    return uuid.uuid4().hex[:8]


def tagged_name(name: str, tag: str, attempt: str | None = None) -> str:
    return f"{name} #ws:{tag}" if attempt is None else f"{name} #ws:{tag}:{attempt}"


def parse_item_tag(name: str) -> tuple[str, str | None] | None:
    """Return ``(tag, attempt)`` from a tagged episode name, or ``None`` if untagged."""
    match = _TAG.search(name)
    if match is None:
        return None
    return match.group(1), match.group(2)


def single_item_key(group_id: str, name: str) -> str | None:
    """Unique persistence key for single-item tagged episodes; ``None`` for bulk or untagged."""
    parsed = parse_item_tag(name)
    if parsed is None:
        return None
    tag, attempt = parsed
    if attempt is not None:
        return None
    return f"{group_id}:{tag}"


def untagged_name(name: str) -> str:
    """The name with its item tag (and attempt mark) taken off; any other name unchanged."""
    return _TAG.sub("", name)


async def read_run(
    episodes: GraphEpisodeTools, group_id: str, run_id: str, count: int
) -> list[TaggedEpisode]:
    """Gather all pages before deciding whether a bulk attempt completed."""
    found: dict[str, TaggedEpisode] = {}
    for start in range(0, count, 200):
        tags = [item_tag(run_id, i) for i in range(start, min(start + 200, count))]
        for episode in await episodes.tagged(group_id, tags):
            found[episode["uuid"]] = episode
    return list(found.values())


@dataclass
class _Settlement:
    by_tag: dict[str, list[TaggedEpisode]]
    stale: list[list[str]]


def _classify(found: list[TaggedEpisode]) -> _Settlement:
    by_tag: dict[str, list[TaggedEpisode]] = defaultdict(list)
    attempts: dict[str, list[tuple[str, TaggedEpisode]]] = defaultdict(list)
    for episode in found:
        parsed = parse_item_tag(episode["name"])
        if parsed is None:
            continue
        tag, attempt = parsed
        if attempt is None:
            by_tag[tag].append(episode)
        else:
            attempts[attempt].append((tag, episode))
    stale: list[list[str]] = []
    for members in attempts.values():
        if not any(ep["linked"] or ep.get("confirmed") for _, ep in members):
            stale.append([ep["uuid"] for _, ep in members])
            continue
        for tag, ep in members:
            by_tag[tag].append(ep)
    return _Settlement(by_tag, stale)


def settle(found: list[TaggedEpisode]) -> tuple[set[str], list[str]]:
    """The complete tags and the UUIDs of episodes of incomplete attempts."""
    result = _classify(found)
    return set(result.by_tag), [uid for attempt in result.stale for uid in attempt]


def _priority(episode: TaggedEpisode) -> tuple[bool, bool, str]:
    """All writers prefer single writes, then linked episodes, then the lowest UUID."""
    parsed = parse_item_tag(episode["name"])
    return bool(parsed and parsed[1]), not episode["linked"], episode["uuid"]


def _stale_batches(attempts: list[list[str]]) -> Iterator[list[str]]:
    """Keep each attempt in one transaction, even if it exceeds the usual batch size."""
    batch: list[str] = []
    for attempt in attempts:
        if batch and len(batch) + len(attempt) > 200:
            yield batch
            batch = []
        batch.extend(attempt)
    if batch:
        yield batch


async def clean_episodes(
    episodes: GraphEpisodeTools,
    group_id: str,
    found: list[TaggedEpisode],
    run_id: str,
    item_count: int,
) -> set[str]:
    """Persist completion before deleting any duplicate that could be its only witness."""
    result = _classify(found)
    extras = [
        ep["uuid"]
        for members in result.by_tag.values()
        for ep in sorted(members, key=_priority)[1:]
    ]
    if not result.stale and not extras:
        return set(result.by_tag)
    run_tags = [item_tag(run_id, i) for i in range(item_count)]
    changed = False
    for batch in _stale_batches(result.stale):
        deleted = await episodes.delete_unlinked(group_id, batch, run_tags)
        if deleted != len(batch):
            changed = True
    for start in range(0, len(extras), 200):
        await episodes.delete_episodes(group_id, extras[start : start + 200], run_tags)
    if changed:
        current = await read_run(episodes, group_id, run_id, item_count)
        return settle(current)[0]
    return set(result.by_tag)
