"""The saved steps of preparing the groups of one council run, and how they are read back.

Each step names its run. The groups are checked against the copy of the graph that they were
made from before they are used.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from typing import Literal

from whitespace.agents._community_store import (
    CommunityStore,
    CouncilScope,
    Scoped,
    decode,
    read_saved,
)
from whitespace.retrieval_errors import CheckpointIntegrityError
from whitespace.tools.graph._communities import CommunityIndex
from whitespace.tools.graph._group_process import Groups
from whitespace.tools.graph._projection import Projection

Reason = Literal[
    "projection_limit",
    "worker_failed",
    "iteration_limit",
    "input_changed",
    "read_failed",
    "deadline",
]


@dataclass(frozen=True, slots=True)
class NoCommunities:
    """The run has no groups. It is the same for all members and does not change."""

    reason: Reason


Communities = CommunityIndex | NoCommunities


class Expiry(Scoped):
    expires: float


class Input(Scoped):
    attempt: str
    projection: Projection


class Output(Scoped):
    attempt: str
    fingerprint: str
    groups: Groups


class Grouping(Scoped):
    attempt: str
    output: str


class Manifest(Scoped):
    """The published result: the name of the groups, or why there are none."""

    version: Literal[1] = 1
    attempt: str = ""
    fingerprint: str = ""
    output: str = ""
    unavailable: Reason | None = None


async def load_published(store: CommunityStore, scope: CouncilScope) -> Communities | None:
    manifest = await read_saved(store, "manifest", Manifest, scope)
    if manifest is None:
        return None
    if manifest.unavailable is not None:
        return NoCommunities(manifest.unavailable)
    given = await read_saved(store, "input", Input, scope)
    if given is None:
        raise CheckpointIntegrityError("Saved data about the knowledge graph is missing.")
    output = await load_output(store, scope, manifest.attempt, manifest.output, given)
    index = await build_index(given, output)
    if index.fingerprint != manifest.fingerprint:
        raise CheckpointIntegrityError("The saved groups of the knowledge graph do not match it.")
    return index


async def load_output(
    store: CommunityStore, scope: CouncilScope, attempt: str, name: str, given: Input
) -> Output:
    """The saved groups, checked against their name and the copy that they were made from."""
    text = await store.load(name)
    if text is None or name != f"output-{given.attempt}-{digest(text)}":
        raise CheckpointIntegrityError("The saved groups of the knowledge graph are damaged.")
    output = decode(text, Output)
    _, fingerprint = await asyncio.to_thread(described, given.projection)
    if (output.scope, output.attempt, output.fingerprint) != (scope, attempt, fingerprint):
        raise CheckpointIntegrityError("The saved groups of the knowledge graph do not match it.")
    if sorted(i for g in output.groups for i in g) != [e.uuid for e in given.projection.entities]:
        raise CheckpointIntegrityError("The saved groups of the knowledge graph do not match it.")
    return output


async def build_index(given: Input, output: Output) -> CommunityIndex:
    return await asyncio.to_thread(
        CommunityIndex, given.projection, output.groups, output.fingerprint
    )


def described(projection: Projection) -> tuple[dict[str, dict[str, int]], str]:
    return projection.neighbours(), projection.fingerprint()


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
