"""Prepares the groups of one owner's graph once for all members of a council run.

The graph is copied at one fixed time, grouped, and compared with a second copy at the same
time before the result is published. A later attempt of the same run takes over what an
earlier one published, and never the result of another run.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime

from whitespace.agents._community_records import (
    Communities,
    Expiry,
    Grouping,
    Input,
    Manifest,
    NoCommunities,
    Output,
    Reason,
    build_index,
    described,
    digest,
    load_output,
    load_published,
)
from whitespace.agents._community_store import (
    CommunityStore,
    CouncilScope,
    read_saved,
    save_first,
)
from whitespace.retrieval_errors import (
    CheckpointIntegrityError,
    CouncilReadError,
    GroupingFailed,
    ProjectionLimitError,
)
from whitespace.timebox import TimeBoxExceeded, within
from whitespace.tools.graph._group_process import Groups, group_bounded
from whitespace.tools.graph_tools import GraphTools

logger = logging.getLogger(__name__)

PREPARE_SECONDS = 75.0
_PUBLISH_SECONDS = 5.0
_GRACE_SECONDS = 4.0

Grouper = Callable[[Mapping[str, Mapping[str, int]], float], Awaitable[Groups]]


async def prepare_communities(
    tools: GraphTools,
    scope: CouncilScope,
    store: CommunityStore,
    *,
    seconds: float = PREPARE_SECONDS,
    group: Grouper = group_bounded,
    clock: Callable[[], float] = time.time,
) -> Communities:
    """The groups of ``scope.owner``, or why there are none, within ``seconds``.

    The time runs from the first attempt of the run. A refused graph, a record of another
    owner, damaged saved data and a failure of ``store`` are raised.
    """
    published = await load_published(store, scope)
    if published is not None:
        return published
    first = Expiry(scope=scope, expires=clock() + PREPARE_SECONDS)
    expiry = await save_first(store, "expiry", first)
    end = time.monotonic() + min(seconds, expiry.expires - clock())
    try:
        left = end - _PUBLISH_SECONDS - time.monotonic()
        if left <= 0:
            raise TimeBoxExceeded("No time is left to group the entities")
        given, output, name = await within(
            _grouped(tools, scope, store, group, left), left, grace=_GRACE_SECONDS
        )
        if not await within(_unchanged(tools, given), max(0.0, end - time.monotonic()), grace=0.5):
            raise GroupingFailed("input_changed")
    except (ProjectionLimitError, GroupingFailed, CouncilReadError) as error:
        return await _publish_none(store, scope, _reason(error))
    except (TimeBoxExceeded, TimeoutError):
        return await _publish_none(store, scope, "deadline")
    manifest = Manifest(
        scope=scope, attempt=given.attempt, fingerprint=output.fingerprint, output=name
    )
    if await save_first(store, "manifest", manifest) != manifest:
        return await _winner(store, scope)
    index = await build_index(given, output)
    logger.info("Grouped the graph into %d groups", len(index))
    return index


async def _grouped(
    tools: GraphTools, scope: CouncilScope, store: CommunityStore, group: Grouper, seconds: float
) -> tuple[Input, Output, str]:
    """The copy of the graph and its groups, from an earlier attempt where one got so far."""
    end = time.monotonic() + seconds
    given = await read_saved(store, "input", Input, scope)
    if given is None:
        as_of = datetime.now(UTC).isoformat()
        projection = await tools.read_projection(scope.owner, as_of)
        fresh = Input(scope=scope, attempt=secrets.token_hex(8), projection=projection)
        given = await save_first(store, "input", fresh)
    elif not await _unchanged(tools, given):
        raise GroupingFailed("input_changed")
    if given.projection.owner != scope.owner:
        raise CheckpointIntegrityError(
            "Saved data about the knowledge graph belongs to another run."
        )
    done = await read_saved(store, "grouping", Grouping, scope)
    if done is not None:
        return given, await load_output(store, scope, done.attempt, done.output, given), done.output
    neighbours, fingerprint = await asyncio.to_thread(described, given.projection)
    groups = await group(neighbours, end - time.monotonic())
    output = Output(scope=scope, attempt=given.attempt, fingerprint=fingerprint, groups=groups)
    text = output.model_dump_json()
    name = f"output-{given.attempt}-{digest(text)}"
    await store.create(name, text)
    await save_first(store, "grouping", Grouping(scope=scope, attempt=given.attempt, output=name))
    return given, output, name


async def _unchanged(tools: GraphTools, given: Input) -> bool:
    """Whether the graph still reads the same for the fixed time of the copy."""
    copy = given.projection
    return await tools.read_projection(copy.owner, copy.as_of) == copy


async def _winner(store: CommunityStore, scope: CouncilScope) -> Communities:
    published = await load_published(store, scope)
    if published is None:
        raise CheckpointIntegrityError("Saved data about the knowledge graph is missing.")
    return published


async def _publish_none(store: CommunityStore, scope: CouncilScope, reason: Reason) -> Communities:
    logger.warning("The council has no groups of entities: %s", reason)
    manifest = Manifest(scope=scope, unavailable=reason)
    if await save_first(store, "manifest", manifest) == manifest:
        return NoCommunities(reason)
    return await _winner(store, scope)


def _reason(error: Exception) -> Reason:
    if isinstance(error, GroupingFailed):
        return error.reason
    return "projection_limit" if isinstance(error, ProjectionLimitError) else "read_failed"
