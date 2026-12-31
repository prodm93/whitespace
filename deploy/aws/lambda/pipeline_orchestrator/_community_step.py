"""The groups of entities of one council call, and their explanations, between durable steps.

Every text is written once, under ``retrieval/v1/<council>/<call>/communities/`` of the job
in the checkpoints bucket, apart from the call's saved searches. The step that makes the
groups and the council step that reads them use the same names, so a step that runs again
takes over what is there.
"""

from __future__ import annotations

from typing import Any

import _stage_state
from _deadline import Deadline
from botocore.exceptions import BotoCoreError, ClientError

from whitespace.agents._community_records import NoCommunities
from whitespace.agents._community_store import CouncilScope
from whitespace.agents._council_explorer import CouncilExploration, CouncilExplorer
from whitespace.retrieval_errors import (
    CheckpointIntegrityError,
    CheckpointStorageError,
    RetrievalOwnershipError,
)

FLOOR_SECONDS = 60.0
CAP_SECONDS = 120.0
# Kept back from the step's time, so that a stopped preparation can still save its outcome.
_PREPARE_RESERVE_SECONDS = 5.0


class BucketStore:
    """The texts of one council call. A failed read or write stops the step."""

    def __init__(self, scope: CouncilScope) -> None:
        if scope.owner != _stage_state.current_owner():
            raise RetrievalOwnershipError("This run belongs to another user.")
        self._job_id = scope.job
        self._folder = f"retrieval/v1/{scope.council}/{scope.call}/communities"

    async def load(self, name: str) -> str | None:
        path = f"{self._folder}/{name}.json"
        try:
            if not await _stage_state._head_exists(self._job_id, path):
                return None
            text = await _stage_state._get(self._job_id, path)
        except (BotoCoreError, ClientError) as error:
            raise _storage_failed(error) from None
        except ValueError:
            text = None
        if not isinstance(text, str):
            raise CheckpointIntegrityError("Saved data about the knowledge graph is damaged.")
        return text

    async def create(self, name: str, text: str) -> bool:
        try:
            _, created = await _stage_state._put(self._job_id, f"{self._folder}/{name}.json", text)
        except (BotoCoreError, ClientError) as error:
            raise _storage_failed(error) from None
        return created


async def prepare_groups(
    explorer: CouncilExplorer, job_id: str, council: str, call: str, deadline: Deadline
) -> dict[str, Any]:
    """Group the graph for the members of a council call, or save why there are no groups."""
    scope = explorer.scope(council, job_id, call)
    seconds = max(0.0, deadline.work() - _PREPARE_RESERVE_SECONDS)
    groups = await explorer.prepare(scope, BucketStore(scope), seconds=seconds)
    return {"grouped": not isinstance(groups, NoCommunities)}


async def saved_exploration(
    explorer: CouncilExplorer, job_id: str, council: str, call: str, deadline: Deadline
) -> CouncilExploration:
    """What the members of a council call explore with, on the groups that were saved."""
    scope = explorer.scope(council, job_id, call)
    return await explorer.saved(scope, BucketStore(scope), work_left=deadline.work())


def _storage_failed(error: Exception) -> CheckpointStorageError:
    return CheckpointStorageError(
        f"The saved progress of this run could not be read or written ({type(error).__name__})."
    )
