"""Bounded-size, write-once completion records and indexed run writes in DynamoDB."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Literal, cast

from whitespace.store import _dynamo_blobs as blobs
from whitespace.store import _dynamo_items as items

logger = logging.getLogger(__name__)

COMPLETION_CHUNK_BYTES = blobs.BLOB_CHUNK_BYTES
encode_completion_payload = blobs.encode_compact_json
split_utf8_chunks = blobs.split_utf8_chunks


def completion_blob_pk(owner: str, kind: str, blob_id: str) -> str:
    return blobs.blob_pk(owner, f"COMPLETION#{kind}", blob_id)


async def _delete_best_effort(table: Any, bpk: str, count: int, label: str) -> None:
    try:
        await blobs.delete_chunks(table, bpk, count)
    except Exception:
        logger.warning("Failed to reclaim %s chunks %s", label, bpk)


def _is_confirmed_client_rejection(error: Any) -> bool:
    """Return True only when DynamoDB positively rejected the write with an HTTP 4xx response."""
    status = (error.response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    return isinstance(status, int) and 400 <= status < 500


async def save_completion(
    table: Any,
    owner: str,
    run_id: str,
    kind: Literal["gap", "idea"],
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Commit a completion outcome write-once, reclaiming only confirmed uncommitted blob chunks."""
    from botocore.exceptions import ClientError

    namespace = f"COMPLETION#{kind}"
    encoded = blobs.encode_compact_json(payload)
    fields, chunk_items, bpk = blobs.build_blob_parts(owner, namespace, encoded)
    pointer: dict[str, Any] = {
        "pk": items.run_completion_pk(owner, kind),
        "sk": run_id,
        **fields,
    }
    await blobs.write_chunks(table, chunk_items)
    try:
        await asyncio.to_thread(
            table.put_item, Item=pointer, ConditionExpression="attribute_not_exists(pk)"
        )
        return payload
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            if bpk is not None and _is_confirmed_client_rejection(error):
                await _delete_best_effort(table, bpk, len(chunk_items), "rejected completion")
            raise
    if bpk is not None:
        await _delete_best_effort(table, bpk, len(chunk_items), "losing completion")
    existing = await get_completion(table, owner, run_id, kind)
    if existing is None:
        raise RuntimeError(f"Completion record vanished for {kind}:{run_id}")
    return existing


async def get_completion(
    table: Any,
    owner: str,
    run_id: str,
    kind: Literal["gap", "idea"],
) -> dict[str, Any] | None:
    """Read a committed completion outcome (inline or chunked) using strongly consistent reads."""
    resp = await asyncio.to_thread(
        table.get_item,
        Key={"pk": items.run_completion_pk(owner, kind), "sk": run_id},
        ConsistentRead=True,
    )
    row = cast("dict[str, Any] | None", resp.get("Item"))
    if row is None:
        return None
    encoded = await blobs.resolve_payload(table, owner, f"COMPLETION#{kind}", row, consistent=True)
    return cast("dict[str, Any]", json.loads(encoded))


async def put_indexed_run(
    table: Any, owner: str, index_pk: str, namespace: str, item: dict[str, Any]
) -> None:
    """Write a bounded run row under the sort key pinned by its index row, reclaiming old blobs."""
    from botocore.exceptions import ClientError

    fields, chunk_items, _new_bpk = blobs.build_blob_parts(
        owner, namespace, str(item["payload"]), content_addressed=True
    )
    packed = {k: v for k, v in item.items() if k != "payload"}
    packed.update(fields)
    await blobs.write_chunks(table, chunk_items)
    old_blob: tuple[str, int] | None = None
    index = items.run_index_item(index_pk, packed["run_id"], packed["sk"])
    try:
        await asyncio.to_thread(
            table.put_item, Item=index, ConditionExpression="attribute_not_exists(pk)"
        )
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
        idx_resp = await asyncio.to_thread(
            table.get_item, Key={"pk": index["pk"], "sk": index["sk"]}, ConsistentRead=True
        )
        existing_idx = cast("dict[str, Any] | None", idx_resp.get("Item"))
        if existing_idx is not None:
            packed = {**packed, "sk": existing_idx["run_sk"]}
            prev_resp = await asyncio.to_thread(
                table.get_item,
                Key={"pk": packed["pk"], "sk": packed["sk"]},
                ConsistentRead=True,
            )
            prev = cast("dict[str, Any] | None", prev_resp.get("Item"))
            if prev is not None and "blob_id" in prev:
                old_blob = (str(prev["blob_id"]), int(prev["chunks"]))
    await asyncio.to_thread(table.put_item, Item=packed)
    if old_blob is not None and old_blob[0] != packed.get("blob_id"):
        await _delete_best_effort(
            table, blobs.blob_pk(owner, namespace, old_blob[0]), old_blob[1], "superseded run"
        )
