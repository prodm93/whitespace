"""The objects that carry a gap analysis from one step to the next, in the checkpoints bucket.

Every object is under ``stage-state/<user_id>/<job_id>/``. Each is written by one step and
only read by the steps after it; a slice's object has its cursor range in its name, so a
slice run again that stops elsewhere writes another object. Every call is one get, head or
write-once put of one named object; nothing lists the bucket. Objects expire after 7 days.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from typing import Any

from _deadline import boto_config
from _runtime import current_owner
from botocore.exceptions import ClientError

from whitespace.tools._vector_cache import VectorCache

logger = logging.getLogger(__name__)

STAGES = ("prepared", "searched", "deduped", "ontology", "cleaned", "identified", "ideated")
_NOT_FOUND_CODES = frozenset({"NoSuchKey", "404", "NotFound"})
_ACCESS_DENIED_CODES = frozenset({"AccessDenied", "403"})


def _client() -> Any:
    import boto3

    return boto3.client(
        "s3",
        region_name=os.environ.get("AWS_REGION", "us-east-1"),
        config=boto_config(),
    )


def _key(job_id: str, name: str) -> str:
    return f"stage-state/{current_owner()}/{job_id}/{name}"


def _client_error_code(exc: ClientError) -> tuple[str, int | None]:
    response = exc.response
    code = str((response.get("Error") or {}).get("Code", ""))
    status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    return code, status if isinstance(status, int) else None


def _is_missing(exc: ClientError, *, bucket: str, key: str) -> bool:
    code, status = _client_error_code(exc)
    if code in _NOT_FOUND_CODES or status == 404:
        return True
    if code in _ACCESS_DENIED_CODES or status == 403:
        logger.warning(
            "Checkpoint head returned access denied (code=%s status=%s) for s3://%s/%s; "
            "treating as absent under no-ListBucket IAM",
            code,
            status,
            bucket,
            key,
        )
        return True
    return False


def _is_precondition_failed(exc: ClientError) -> bool:
    code, status = _client_error_code(exc)
    return code == "PreconditionFailed" or status == 412


def _put_sync(bucket: str, key: str, body: bytes) -> None:
    _client().put_object(Bucket=bucket, Key=key, Body=body, IfNoneMatch="*")


def _get_sync(bucket: str, key: str) -> Any:
    answer = _client().get_object(Bucket=bucket, Key=key)
    body = answer["Body"]
    try:
        return json.loads(body.read())
    finally:
        body.close()


def _head_sync(bucket: str, key: str) -> None:
    _client().head_object(Bucket=bucket, Key=key)


async def _put(job_id: str, name: str, value: Any) -> tuple[str, bool]:
    body = json.dumps(value).encode("utf-8")
    bucket, key = os.environ["CHECKPOINTS_BUCKET"], _key(job_id, name)
    try:
        await asyncio.to_thread(_put_sync, bucket, key, body)
    except ClientError as exc:
        if _is_precondition_failed(exc):
            return name, False
        raise
    return name, True


async def _get(job_id: str, name: str) -> Any:
    bucket, key = os.environ["CHECKPOINTS_BUCKET"], _key(job_id, name)
    return await asyncio.to_thread(_get_sync, bucket, key)


async def _head_exists(job_id: str, name: str) -> bool:
    bucket, key = os.environ["CHECKPOINTS_BUCKET"], _key(job_id, name)
    try:
        await asyncio.to_thread(_head_sync, bucket, key)
        return True
    except ClientError as exc:
        if _is_missing(exc, bucket=bucket, key=key):
            return False
        raise


def _stage_name(stage: str, call: str | None) -> str:
    return f"stage-{stage}.json" if call is None else f"stage-{stage}-{call}.json"


async def stage_exists(job_id: str, stage: str, *, call: str | None = None) -> bool:
    """Return whether a stage's checkpoint object was already written, without reading it."""
    if stage not in STAGES:
        raise ValueError(f"Unknown stage {stage!r}")
    return await _head_exists(job_id, _stage_name(stage, call))


async def save_stage(
    job_id: str, stage: str, state: dict[str, Any], *, call: str | None = None
) -> bool:
    """Write a stage's object once; returns False when an existing object was preserved."""
    if stage not in STAGES:
        raise ValueError(f"Unknown stage {stage!r}")
    _, created = await _put(job_id, _stage_name(stage, call), state)
    return created


async def load_stage(job_id: str, stage: str, *, call: str | None = None) -> dict[str, Any]:
    state: dict[str, Any] = await _get(job_id, _stage_name(stage, call))
    return state


async def save_progress(job_id: str, start: int, next_: int, progress: dict[str, Any]) -> str:
    name, _ = await _put(job_id, f"dedup-{start}-{next_}.json", progress)
    return name


async def load_progress(job_id: str, name: str) -> dict[str, Any]:
    progress: dict[str, Any] = await _get(job_id, name)
    return progress


def _slice_name(slice_id: str) -> str:
    return f"slice-{slice_id}.json"


async def slice_exists(job_id: str, slice_id: str) -> bool:
    """Return whether a slice decision object was already committed."""
    return await _head_exists(job_id, _slice_name(slice_id))


async def save_slice(job_id: str, slice_id: str, decision: dict[str, Any]) -> bool:
    """Write a slice decision once; returns False when an existing decision was preserved."""
    _, created = await _put(job_id, _slice_name(slice_id), decision)
    return created


async def load_slice(job_id: str, slice_id: str) -> dict[str, Any]:
    decision: dict[str, Any] = await _get(job_id, _slice_name(slice_id))
    return decision


async def save_vectors(
    job_id: str, phase: str, start: int, next_: int, vectors: dict[str, list[float]]
) -> str:
    """Persist slice vectors under a content-derived name so abandoned writes never collide."""
    pairs = [[text, vector] for text, vector in sorted(vectors.items())]
    digest = hashlib.sha256(json.dumps(pairs).encode("utf-8")).hexdigest()[:16]
    name, _ = await _put(job_id, f"vectors-{phase}-{start}-{next_}-{digest}.json", pairs)
    return name


async def save_named_vectors(job_id: str, phase: str, vectors: dict[str, list[float]]) -> str:
    """Persist added vectors under a content-derived name so retries never collide."""
    pairs = [[text, vector] for text, vector in sorted(vectors.items())]
    digest = hashlib.sha256(json.dumps(pairs).encode("utf-8")).hexdigest()[:16]
    name, _ = await _put(job_id, f"vectors-{phase}-{digest}.json", pairs)
    return name


async def load_cache(job_id: str, names: list[str]) -> VectorCache:
    """A cache of exactly the vectors in the named objects, read in the order given; a text
    in two objects keeps the vector of the later one."""
    entries: dict[str, list[float]] = {}
    for name in names:
        for text, vector in await _get(job_id, name):
            entries[text] = vector
    return VectorCache(entries)
