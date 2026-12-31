"""Graph evidence of the councils: facts and sources, and the stable keys they are cited by."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

FACT_CHARS = 500
EXCERPT_CHARS = 800
NAME_CHARS = 120

SourceStatus = Literal["read", "missing", "unread", "omitted"]
CoverageStatus = Literal["hits", "empty", "failed", "timed_out", "unusable"]


class SavedModel(BaseModel):
    """A value that is saved between steps: immutable, and strict when it is read back."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class EvidenceSource(SavedModel):
    """An original source: the start of its text, or why there is none."""

    source_id: str
    name: str = ""
    date: str = ""
    excerpt: str = ""
    clipped: bool = False
    status: SourceStatus = "unread"


class EvidenceRecord(SavedModel):
    """A directed fact of the graph under its own ID."""

    record_id: str
    kind: Literal["fact"] = "fact"
    relation: str
    origin_id: str
    target_id: str
    origin_name: str = ""
    target_name: str = ""
    content: str
    clipped: bool = False
    valid_from: str = ""
    valid_until: str = ""
    recorded: str = ""
    source_ids: tuple[str, ...] = ()
    more_sources: int = 0


class KeyedRecord(SavedModel):
    """A record under the citation key the agents use for it."""

    key: str
    record: EvidenceRecord


class PositionCoverage(SavedModel):
    """What the search for one selected need found; ``keys`` are its facts, best first."""

    position: int
    status: CoverageStatus
    source_incomplete: bool = False
    keys: tuple[str, ...] = ()


class EvidencePack(SavedModel):
    """The evidence of one run. ``omitted`` counts the results that were found but not kept."""

    coverage: tuple[PositionCoverage, ...]
    records: tuple[KeyedRecord, ...] = ()
    sources: tuple[EvidenceSource, ...] = ()
    omitted: int = 0


def clip(text: str, limit: int) -> tuple[str, bool]:
    """The start of ``text`` and whether something was cut off."""
    return (text, False) if len(text) <= limit else (text[:limit].rstrip(), True)
