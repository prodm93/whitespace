"""The graph records of a council's members as a value of its saved state."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from whitespace.agents._role_evidence import RoleEvidence
from whitespace.orchestration._state_codec import Codec
from whitespace.retrieval_errors import CheckpointIntegrityError


def saved_records(entries: Mapping[str, Any]) -> dict[str, RoleEvidence]:
    """The graph records of each member that has an entry; a damaged entry is fatal."""
    try:
        return {role: RoleEvidence.model_validate(entry) for role, entry in entries.items()}
    except (AttributeError, ValidationError):
        raise CheckpointIntegrityError("The saved graph records of this run are damaged.") from None


def _checked(entries: Any) -> Any:
    saved_records(entries)
    return entries


RECORDS: Codec = (_checked, _checked)
