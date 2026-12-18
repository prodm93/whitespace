from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Literal, cast

from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.idea import IdeationProposal
from whitespace.schemas.research import RawFinding
from whitespace.store import _dynamo_blobs as blobs
from whitespace.store import _dynamo_completions as completions
from whitespace.store import _dynamo_items as items
from whitespace.store.base import GapRun, IdeaRun, SessionStore
from whitespace.tenant import require_tenant_id

logger = logging.getLogger(__name__)

_MAX_PAGES = 1000


class DynamoSessionStore(SessionStore):
    """DynamoDB-backed session store for SaaS mode, bound to one tenant's partition."""

    def __init__(self, table_name: str, region: str, *, owner: str) -> None:
        self._owner = require_tenant_id(owner)
        import boto3
        from botocore.config import Config as BotoConfig

        config = BotoConfig(
            connect_timeout=5.0, read_timeout=15.0, retries={"total_max_attempts": 1}
        )
        self._table = boto3.resource("dynamodb", region_name=region, config=config).Table(
            table_name
        )

    async def _put(self, item: dict[str, object]) -> None:
        await asyncio.to_thread(self._table.put_item, Item=item)

    async def _get(self, pk: str, sk: str) -> dict[str, Any] | None:
        response = await asyncio.to_thread(
            self._table.get_item, Key={"pk": pk, "sk": sk}, ConsistentRead=True
        )
        return cast("dict[str, Any] | None", response.get("Item"))

    async def _query(self, pk: str, *, limit: int | None = None) -> list[dict[str, Any]]:
        """Query rows for ``pk`` descending; raises ``RuntimeError`` past ``_MAX_PAGES`` pages."""
        from boto3.dynamodb.conditions import Key

        kwargs: dict[str, object] = {
            "KeyConditionExpression": Key("pk").eq(pk),
            "ScanIndexForward": False,
        }
        if limit is not None:
            kwargs["Limit"] = limit
        rows: list[dict[str, Any]] = []
        for _ in range(_MAX_PAGES):
            response = await asyncio.to_thread(self._table.query, **kwargs)
            rows.extend(cast("list[dict[str, Any]]", response.get("Items", [])))
            last_key = response.get("LastEvaluatedKey")
            if limit is not None or not last_key:
                return rows
            kwargs["ExclusiveStartKey"] = last_key
        raise RuntimeError(f"The history of {pk} has more than {_MAX_PAGES} pages")

    async def save_gap_run(self, run: GapRun) -> None:
        item = items.gap_run_to_item(self._owner, run)
        await completions.put_indexed_run(
            self._table, self._owner, items.gap_run_index_pk(self._owner), "GAPRUN", item
        )

    async def save_idea_run(self, run: IdeaRun) -> None:
        item = items.idea_run_to_item(self._owner, run)
        await completions.put_indexed_run(
            self._table, self._owner, items.idea_run_index_pk(self._owner), "IDEARUN", item
        )

    async def list_gap_runs(self) -> list[GapRun]:
        rows = await self._query(items.gap_run_pk(self._owner))
        return [
            items.item_to_gap_run(await blobs.unpack_row(self._table, self._owner, "GAPRUN", r))
            for r in rows
        ]

    async def list_idea_runs(
        self, gap_run_id: str | None = None, *, job_id: str | None = None
    ) -> list[IdeaRun]:
        rows = await self._query(items.idea_run_pk(self._owner))
        if gap_run_id is not None:
            rows = [r for r in rows if r.get("gap_run_id") == gap_run_id]
        runs = [
            items.item_to_idea_run(await blobs.unpack_row(self._table, self._owner, "IDEARUN", r))
            for r in rows
        ]
        return runs if job_id is None else [r for r in runs if r.job_id == job_id]

    async def _get_run(self, index_pk: str, run_pk: str, run_id: str) -> dict[str, Any] | None:
        index = await self._get(index_pk, run_id)
        return None if index is None else await self._get(run_pk, index["run_sk"])

    async def get_gap_run(self, run_id: str) -> GapRun | None:
        row = await self._get_run(
            items.gap_run_index_pk(self._owner), items.gap_run_pk(self._owner), run_id
        )
        if row is None:
            return None
        return items.item_to_gap_run(
            await blobs.unpack_row(self._table, self._owner, "GAPRUN", row)
        )

    async def get_idea_run(self, run_id: str) -> IdeaRun | None:
        row = await self._get_run(
            items.idea_run_index_pk(self._owner), items.idea_run_pk(self._owner), run_id
        )
        if row is None:
            return None
        return items.item_to_idea_run(
            await blobs.unpack_row(self._table, self._owner, "IDEARUN", row)
        )

    async def get_all_previous_needs(self) -> list[UnmetNeed]:
        return [need for run in await self.list_gap_runs() for need in run.needs]

    async def get_all_previous_proposals(self) -> list[IdeationProposal]:
        return [p for run in await self.list_idea_runs() for p in run.proposals]

    async def get_latest_gap_run(self) -> GapRun | None:
        rows = await self._query(items.gap_run_pk(self._owner), limit=1)
        if not rows:
            return None
        return items.item_to_gap_run(
            await blobs.unpack_row(self._table, self._owner, "GAPRUN", rows[0])
        )

    async def save_raw_findings(self, run_id: str, findings: list[RawFinding]) -> None:
        if not findings:
            return
        packed = [
            await blobs.pack_item(
                self._table, self._owner, "FINDINGS", items.finding_to_item(self._owner, run_id, f)
            )
            for f in findings
        ]
        await blobs.write_batch(self._table, packed)
        logger.info("DynamoSessionStore: saved %d raw findings for run %s", len(findings), run_id)

    async def list_raw_findings(self, run_id: str | None = None) -> list[RawFinding]:
        rows = await self._query(items.findings_pk(self._owner))
        if run_id is not None:
            rows = [r for r in rows if r.get("run_id") == run_id]
        rows.sort(key=lambda r: r["found_at"], reverse=True)
        return [
            items.item_to_finding(await blobs.unpack_row(self._table, self._owner, "FINDINGS", r))
            for r in rows
        ]

    async def save_discards(
        self,
        run_id: str,
        kind: str,
        entries: list[dict[str, str]],
        *,
        timestamp: datetime | None = None,
    ) -> None:
        if not entries:
            return
        rows = [
            await blobs.pack_discard_row(
                self._table,
                self._owner,
                kind,
                items.discard_to_item(self._owner, run_id, kind, entry, created_at=timestamp),
                items.discard_fields(entry),
            )
            for entry in entries
        ]
        await blobs.write_batch(self._table, rows)
        logger.info("DynamoSessionStore: saved %d %s discards", len(entries), kind)

    async def list_discards(self, kind: str | None = None) -> list[dict[str, str]]:
        kinds = (kind,) if kind is not None else items.DISCARD_KINDS
        rows: list[dict[str, Any]] = []
        for one_kind in kinds:
            rows.extend(await self._query(items.discard_pk(self._owner, one_kind)))
        rows.sort(key=lambda r: r["created_at"], reverse=True)
        return [
            items.item_to_discard(
                await blobs.unpack_row(self._table, self._owner, f"DISCARD#{r['kind']}", r)
            )
            for r in rows
        ]

    async def mark_empty_run(self, run_id: str, kind: Literal["gap", "idea"]) -> None:
        await self._put({"pk": items.empty_run_pk(self._owner, kind), "sk": run_id})

    async def is_empty_run(self, run_id: str, kind: Literal["gap", "idea"]) -> bool:
        return await self._get(items.empty_run_pk(self._owner, kind), run_id) is not None

    async def save_run_completion(
        self, run_id: str, kind: Literal["gap", "idea"], payload: dict[str, Any]
    ) -> dict[str, Any]:
        return await completions.save_completion(self._table, self._owner, run_id, kind, payload)

    async def get_run_completion(
        self, run_id: str, kind: Literal["gap", "idea"]
    ) -> dict[str, Any] | None:
        return await completions.get_completion(self._table, self._owner, run_id, kind)
