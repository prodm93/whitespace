from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.idea import IdeationProposal
from whitespace.schemas.research import RawFinding
from whitespace.store._dynamo_blobs import encode_compact_json
from whitespace.store._identities import discard_identity, finding_identity, identity_digest
from whitespace.store.base import GapRun, IdeaRun

DISCARD_KINDS = ("gap", "idea")


def gap_run_pk(owner: str) -> str:
    return f"USER#{owner}#GAPRUN"


def idea_run_pk(owner: str) -> str:
    return f"USER#{owner}#IDEARUN"


def gap_run_index_pk(owner: str) -> str:
    return f"USER#{owner}#GAPRUN#INDEX"


def idea_run_index_pk(owner: str) -> str:
    return f"USER#{owner}#IDEARUN#INDEX"


def run_index_item(index_pk: str, run_id: str, run_sk: str) -> dict[str, Any]:
    """The one index row of a run ID; ``run_sk`` is the sort key of the run's own row."""
    return {"pk": index_pk, "sk": run_id, "run_sk": run_sk}


def findings_pk(owner: str) -> str:
    return f"USER#{owner}#FINDINGS"


def discard_pk(owner: str, kind: str) -> str:
    return f"USER#{owner}#DISCARD#{kind}"


def empty_run_pk(owner: str, kind: str) -> str:
    return f"USER#{owner}#EMPTYRUN#{kind}"


def run_completion_pk(owner: str, kind: str) -> str:
    return f"USER#{owner}#COMPLETION#{kind}"


def gap_run_to_item(owner: str, run: GapRun) -> dict[str, Any]:
    return {
        "pk": gap_run_pk(owner),
        "sk": f"{run.timestamp.isoformat()}#{run.run_id}",
        "run_id": run.run_id,
        "payload": encode_compact_json(run.model_dump(mode="json")),
    }


def item_to_gap_run(item: dict[str, Any]) -> GapRun:
    return GapRun.model_validate_json(item["payload"])


def idea_run_to_item(owner: str, run: IdeaRun) -> dict[str, Any]:
    return {
        "pk": idea_run_pk(owner),
        "sk": f"{run.timestamp.isoformat()}#{run.run_id}",
        "run_id": run.run_id,
        "gap_run_id": run.gap_run_id,
        "payload": encode_compact_json(run.model_dump(mode="json")),
    }


def item_to_idea_run(item: dict[str, Any]) -> IdeaRun:
    return IdeaRun.model_validate_json(item["payload"])


def finding_to_item(owner: str, run_id: str, finding: RawFinding) -> dict[str, Any]:
    return {
        "pk": findings_pk(owner),
        "sk": f"{run_id}#{identity_digest(finding_identity(finding))}",
        "run_id": run_id,
        "found_at": finding.found_at.isoformat(),
        "payload": encode_compact_json(finding.model_dump(mode="json")),
    }


def item_to_finding(item: dict[str, Any]) -> RawFinding:
    return RawFinding.model_validate_json(item["payload"])


def discard_fields(entry: dict[str, str]) -> dict[str, str]:
    return {
        "title": entry.get("title", ""),
        "description": entry.get("description", ""),
        "reason": entry.get("reason", ""),
        "domain": entry.get("domain", ""),
    }


def discard_to_item(
    owner: str,
    run_id: str,
    kind: str,
    entry: dict[str, str],
    *,
    created_at: datetime | None = None,
) -> dict[str, Any]:
    ts = (created_at if created_at is not None else datetime.now(UTC)).isoformat()
    return {
        "pk": discard_pk(owner, kind),
        "sk": f"{run_id}#{identity_digest(discard_identity(entry))}",
        "created_at": ts,
        "run_id": run_id,
        "kind": kind,
        **discard_fields(entry),
    }


def item_to_discard(item: dict[str, Any]) -> dict[str, str]:
    if "payload" in item:
        fields = json.loads(item["payload"])
        return {
            "kind": item["kind"],
            "title": str(fields.get("title", "")),
            "description": str(fields.get("description", "")),
            "reason": str(fields.get("reason", "")),
            "domain": str(fields.get("domain", "")),
        }
    return {
        "kind": item["kind"],
        "title": item["title"],
        "description": item["description"],
        "reason": item["reason"],
        "domain": item.get("domain", ""),
    }


def needs_from_gap_run_item(item: dict[str, Any]) -> list[UnmetNeed]:
    return item_to_gap_run(item).needs


def proposals_from_idea_run_item(item: dict[str, Any]) -> list[IdeationProposal]:
    return item_to_idea_run(item).proposals
