"""What the search for one selected need found, cut to what one saved object holds."""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel

from whitespace.agents._graph_evidence import EvidenceRecord, EvidenceSource, SavedModel

# A saved result is at most 16 KiB; 512 bytes of it are for the labels it is saved with.
_RESULT_BYTES = 16 * 1024 - 512


class Outcome(SavedModel):
    """How the search of one brief ended, and how many facts it found."""

    status: Literal["hits", "empty", "failed", "timed_out"]
    found: int = 0
    source_incomplete: bool = False


class BriefResult(Outcome):
    """The outcome of one brief with its facts, best first."""

    brief: str
    records: tuple[EvidenceRecord, ...] = ()
    sources: tuple[EvidenceSource, ...] = ()


def encoded_size(value: BaseModel) -> int:
    """The bytes that ``value`` takes as a saved JSON object."""
    return len(json.dumps(value.model_dump(mode="json")).encode("utf-8"))


def fit_result(result: BriefResult) -> BriefResult:
    """Cut a result to what one saved object holds: source text first, then whole facts.

    The lowest ranks go first. The number of facts found is always kept.
    """
    while encoded_size(result) > _RESULT_BYTES and result.sources:
        quoted = [i for i, source in enumerate(result.sources) if source.excerpt]
        if not quoted:
            break
        sources = list(result.sources)
        sources[quoted[-1]] = without_excerpt(sources[quoted[-1]])
        result = result.model_copy(update={"sources": tuple(sources)})
    while encoded_size(result) > _RESULT_BYTES and result.records:
        records = result.records[:-1]
        needed = {i for record in records for i in record.source_ids}
        sources = [source for source in result.sources if source.source_id in needed]
        result = result.model_copy(update={"records": records, "sources": tuple(sources)})
    return result


def without_excerpt(source: EvidenceSource) -> EvidenceSource:
    if not source.excerpt:
        return source
    return source.model_copy(update={"excerpt": "", "clipped": False, "status": "omitted"})
