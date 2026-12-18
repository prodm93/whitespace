"""Bounded-size UTF-8 blob chunking for DynamoDB session-store items.

Reads use ``table.query`` on the blob partition key so read-only Lambdas such as
``runs_reader`` (which carry ``dynamodb:Query`` without ``dynamodb:GetItem``) can
reconstruct chunked runs without IAM changes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from typing import Any, cast

BLOB_CHUNK_BYTES = 250_000
_MAX_BLOB_PAGES = 100


def blob_pk(owner: str, namespace: str, blob_id: str) -> str:
    return f"USER#{owner}#{namespace}#BLOB#{blob_id}"


def encode_compact_json(data: Any) -> str:
    """Compact UTF-8 JSON without ASCII-escaping bloat."""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def split_utf8_chunks(text: str, max_bytes: int = BLOB_CHUNK_BYTES) -> list[str]:
    """Split ``text`` into valid UTF-8 chunks whose byte length is at most ``max_bytes``."""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return [text]
    chunks: list[str] = []
    pos = 0
    total = len(raw)
    while pos < total:
        end = min(pos + max_bytes, total)
        while end < total and end > pos and (raw[end] & 0xC0) == 0x80:
            end -= 1
        if end == pos:
            end = min(pos + max_bytes, total)
        chunks.append(raw[pos:end].decode("utf-8"))
        pos = end
    return chunks


def build_blob_parts(
    owner: str,
    namespace: str,
    encoded: str,
    *,
    max_bytes: int = BLOB_CHUNK_BYTES,
    content_addressed: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]], str | None]:
    """Return ``(pointer_fields, chunk_items, blob_partition_key)`` for an encoded JSON string."""
    raw = encoded.encode("utf-8")
    if len(raw) <= max_bytes:
        return {"payload": encoded}, [], None
    blob_id = hashlib.sha256(raw).hexdigest()[:32] if content_addressed else uuid.uuid4().hex
    bpk = blob_pk(owner, namespace, blob_id)
    parts = split_utf8_chunks(encoded, max_bytes)
    chunk_items = [
        {"pk": bpk, "sk": f"{index:04d}", "chunk": part} for index, part in enumerate(parts)
    ]
    return {"blob_id": blob_id, "chunks": len(parts)}, chunk_items, bpk


async def write_chunks(table: Any, chunk_items: list[dict[str, Any]]) -> None:
    """Write blob chunk items via ``batch_writer``."""
    if not chunk_items:
        return

    def _write() -> None:
        with table.batch_writer(overwrite_by_pkeys=["pk", "sk"]) as batch:
            for chunk_item in chunk_items:
                batch.put_item(Item=chunk_item)

    await asyncio.to_thread(_write)


async def delete_chunks(table: Any, bpk: str, count: int) -> None:
    """Delete ``count`` blob chunk items under ``bpk``."""
    if count <= 0:
        return

    def _delete() -> None:
        with table.batch_writer(overwrite_by_pkeys=["pk", "sk"]) as batch:
            for index in range(count):
                batch.delete_item(Key={"pk": bpk, "sk": f"{index:04d}"})

    await asyncio.to_thread(_delete)


async def read_blob(
    table: Any,
    bpk: str,
    expected_chunks: int,
    *,
    consistent: bool = True,
) -> str:
    """Reassemble a chunked payload using ``table.query`` on ``bpk``."""
    from boto3.dynamodb.conditions import Key

    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("pk").eq(bpk),
        "ScanIndexForward": True,
        "ConsistentRead": consistent,
    }
    rows: list[dict[str, Any]] = []
    for _ in range(_MAX_BLOB_PAGES):
        resp = await asyncio.to_thread(table.query, **kwargs)
        rows.extend(cast("list[dict[str, Any]]", resp.get("Items", [])))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        kwargs["ExclusiveStartKey"] = last_key
    by_sk = {str(r["sk"]): str(r["chunk"]) for r in rows}
    parts: list[str] = []
    for index in range(expected_chunks):
        sk = f"{index:04d}"
        if sk not in by_sk:
            raise RuntimeError(f"Blob chunk {sk} missing for {bpk}")
        parts.append(by_sk[sk])
    return "".join(parts)


async def resolve_payload(
    table: Any,
    owner: str,
    namespace: str,
    row: dict[str, Any],
    *,
    consistent: bool = True,
) -> str:
    """Return the JSON payload from an inline or chunked DynamoDB row."""
    if "payload" in row:
        return str(row["payload"])
    bpk = blob_pk(owner, namespace, str(row["blob_id"]))
    return await read_blob(table, bpk, int(row["chunks"]), consistent=consistent)


async def pack_item(table: Any, owner: str, namespace: str, item: dict[str, Any]) -> dict[str, Any]:
    """Move an oversized ``payload`` attribute into bounded UTF-8 blob chunks."""
    fields, chunk_items, _bpk = build_blob_parts(
        owner, namespace, str(item["payload"]), content_addressed=True
    )
    await write_chunks(table, chunk_items)
    packed = {k: v for k, v in item.items() if k != "payload"}
    packed.update(fields)
    return packed


async def unpack_row(table: Any, owner: str, namespace: str, row: dict[str, Any]) -> dict[str, Any]:
    """Hydrate a chunked row back into an inline ``payload`` dict."""
    if "blob_id" not in row:
        return row
    payload = await resolve_payload(table, owner, namespace, row)
    return {**row, "payload": payload}


async def pack_discard_row(
    table: Any,
    owner: str,
    kind: str,
    row: dict[str, Any],
    fields_dict: dict[str, str],
) -> dict[str, Any]:
    """Chunk an oversized discard into blob items while keeping small discards flat."""
    encoded = encode_compact_json(fields_dict)
    if len(encoded.encode("utf-8")) <= BLOB_CHUNK_BYTES:
        return row
    fields, chunk_items, _bpk = build_blob_parts(
        owner, f"DISCARD#{kind}", encoded, content_addressed=True
    )
    await write_chunks(table, chunk_items)
    return {
        "pk": row["pk"],
        "sk": row["sk"],
        "created_at": row["created_at"],
        "run_id": row["run_id"],
        "kind": row["kind"],
        **fields,
    }


async def write_batch(table: Any, rows: list[dict[str, Any]]) -> None:
    """Write ``rows`` through DynamoDB ``batch_writer``."""

    def _put_all() -> None:
        with table.batch_writer(overwrite_by_pkeys=["pk", "sk"]) as batch:
            for row in rows:
                batch.put_item(Item=row)

    await asyncio.to_thread(_put_all)
