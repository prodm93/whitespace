"""Where a council keeps its groups and descriptions: texts that are written once."""

from __future__ import annotations

from typing import Protocol, TypeVar

from pydantic import ValidationError

from whitespace.agents._graph_evidence import SavedModel
from whitespace.retrieval_errors import CheckpointIntegrityError


class CouncilScope(SavedModel):
    """The one council run that saved texts belong to."""

    owner: str
    job: str
    council: str
    call: str


class Scoped(SavedModel):
    """A saved value that names its council run."""

    scope: CouncilScope


T = TypeVar("T", bound=SavedModel)
S = TypeVar("S", bound=Scoped)


class CommunityStore(Protocol):
    """Named texts of one council run. A failure of the storage itself is raised."""

    async def load(self, name: str) -> str | None:
        """The text under ``name``, or ``None`` when nothing was saved there."""

    async def create(self, name: str, text: str) -> bool:
        """Save ``text`` unless the name is taken; return whether it was saved."""


class MemoryStore:
    """Keeps the texts for the lifetime of one council run in this process."""

    def __init__(self) -> None:
        self._texts: dict[str, str] = {}

    async def load(self, name: str) -> str | None:
        return self._texts.get(name)

    async def create(self, name: str, text: str) -> bool:
        if name in self._texts:
            return False
        self._texts[name] = text
        return True


async def read_saved(
    store: CommunityStore, name: str, model: type[S], scope: CouncilScope
) -> S | None:
    """The checked value under ``name``; a damaged or foreign one is fatal."""
    text = await store.load(name)
    if text is None:
        return None
    value = decode(text, model)
    if value.scope != scope:
        raise CheckpointIntegrityError(
            "Saved data about the knowledge graph belongs to another run."
        )
    return value


async def save_first(store: CommunityStore, name: str, value: S) -> S:
    """Save ``value`` unless another attempt was first; return what is saved now."""
    if await store.create(name, value.model_dump_json()):
        return value
    winner = await read_saved(store, name, type(value), value.scope)
    if winner is None:
        raise CheckpointIntegrityError("Saved data about the knowledge graph is missing.")
    return winner


def decode(text: str, model: type[T]) -> T:
    try:
        return model.model_validate_json(text)
    except ValidationError:
        raise CheckpointIntegrityError("Saved data about the knowledge graph is damaged.") from None
