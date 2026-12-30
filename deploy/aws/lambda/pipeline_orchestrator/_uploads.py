"""The caller's uploaded documents: ownership, verified identity, and bounded local download."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
from pathlib import Path
from typing import Any

from _deadline import boto_config, check_deadline
from _upload_transfer import (
    UploadIdentityError as UploadIdentityError,
)
from _upload_transfer import (
    UploadPathError as UploadPathError,
)
from _upload_transfer import (
    UploadSizeLimitError as UploadSizeLimitError,
)
from _upload_transfer import (
    download_verified,
    prune_unused_uploads,
    refused_upload,
)

from whitespace._document_formats import FOREIGN_UPLOAD

_UPLOADS_BUCKET = os.environ.get("UPLOADS_BUCKET", "")
_AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
_TMP_ROOT = "/tmp/whitespace"
MAX_TOTAL_UPLOAD_BYTES = 2048 * 1024 * 1024
_SAFE_EXT = re.compile(r"^\.[a-z0-9]{1,15}$")


def upload_keys(session_snap: dict[str, Any]) -> list[str]:
    """The profile files, then the domain files, each key once."""
    keys = list(session_snap.get("profile_paths", [])) + list(session_snap.get("doc_paths", []))
    return list(dict.fromkeys(keys))


def owned_key(path: object, user_id: str) -> bool:
    """Return whether ``path`` is an upload key of ``user_id`` with no empty or ``..`` segment."""
    if not isinstance(path, str):
        return False
    prefix = f"uploads/{user_id}/"
    if not path.startswith(prefix) or not path[len(prefix) :]:
        return False
    return all(segment not in ("", "..") for segment in path.split("/"))


def owned_keys(paths: object, user_id: str) -> bool:
    """Return whether ``paths`` is a list whose every item is an upload key of ``user_id``."""
    if not isinstance(paths, list):
        return False
    return all(owned_key(path, user_id) for path in paths)


def _safe_extension(key: str) -> str:
    suffix = Path(os.path.basename(key)).suffix.lower()
    return suffix if _SAFE_EXT.fullmatch(suffix) else ""


def _local_path_for(
    user_id: str,
    key: str,
    *,
    etag: str = "",
    version_id: str = "",
    size: int = 0,
) -> str:
    identity = f"{key}\0{etag}\0{version_id}\0{size}"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
    return os.path.normpath(os.path.join(_TMP_ROOT, user_id, f"{digest}{_safe_extension(key)}"))


def _enforce_total_limit(total_bytes: int) -> None:
    if total_bytes > MAX_TOTAL_UPLOAD_BYTES:
        limit_mb = MAX_TOTAL_UPLOAD_BYTES // (1024 * 1024)
        raise UploadSizeLimitError(
            f"The uploaded files exceed the {limit_mb} MB storage limit of one run. "
            "Upload fewer or smaller files."
        )


def check_upload_sizes(paths: list[str], user_id: str) -> dict[str, Any]:
    """Verify ownership, remote object identity, and combined byte size for every upload key."""
    import boto3

    for path in paths:
        if not owned_key(path, user_id):
            raise UploadPathError(FOREIGN_UPLOAD)
    if not paths:
        return {"total_bytes": 0, "objects": {}}
    total_bytes = 0
    objects: dict[str, dict[str, Any]] = {}
    for key in dict.fromkeys(paths):
        s3 = boto3.client("s3", region_name=_AWS_REGION, config=boto_config())
        head = s3.head_object(Bucket=_UPLOADS_BUCKET, Key=key)
        check_deadline()
        raw_size = head.get("ContentLength")
        if isinstance(raw_size, bool) or not isinstance(raw_size, int) or raw_size < 0:
            raise refused_upload(key, "has no size that can be checked")
        etag = head.get("ETag")
        if not isinstance(etag, str) or not etag:
            raise refused_upload(key, "has no version that can be checked")
        version_id = head.get("VersionId")
        objects[key] = {
            "etag": etag,
            "version_id": version_id if isinstance(version_id, str) else "",
            "size": raw_size,
        }
        total_bytes += raw_size
        _enforce_total_limit(total_bytes)
    return {"total_bytes": total_bytes, "objects": objects}


def _download_verified(s3: Any, key: str, local_path: str, meta: dict[str, Any]) -> None:
    download_verified(s3, _UPLOADS_BUCKET, key, local_path, meta)


def _ensure_downloaded(key: str, local_path: str, meta: dict[str, Any]) -> None:
    import boto3

    expected_size = int(meta["size"])
    if os.path.exists(local_path) and os.path.getsize(local_path) == expected_size:
        return
    s3 = boto3.client("s3", region_name=_AWS_REGION, config=boto_config())
    _download_verified(s3, key, local_path, meta)


async def localise_paths(
    paths: list[str],
    user_id: str,
    *,
    manifest: dict[str, dict[str, Any]] | None = None,
) -> list[str]:
    """Download the caller's uploads into ``_TMP_ROOT/<user_id>/`` against verified identity."""
    for path in paths:
        if not owned_key(path, user_id):
            raise UploadPathError(FOREIGN_UPLOAD)
    if not paths:
        return []
    unique_keys = list(dict.fromkeys(paths))
    if manifest is not None and all(key in manifest for key in unique_keys):
        objects = {key: manifest[key] for key in unique_keys}
        _enforce_total_limit(sum(int(objects[key]["size"]) for key in unique_keys))
    else:
        objects = (await asyncio.to_thread(check_upload_sizes, paths, user_id))["objects"]
        if manifest is not None:
            manifest.update(objects)
    targets = [
        _local_path_for(
            user_id,
            key,
            etag=str(objects[key].get("etag", "")),
            version_id=str(objects[key].get("version_id", "")),
            size=int(objects[key]["size"]),
        )
        for key in paths
    ]
    await asyncio.to_thread(prune_unused_uploads, _TMP_ROOT, set(targets))
    await asyncio.to_thread(os.makedirs, f"{_TMP_ROOT}/{user_id}", exist_ok=True)
    seen: set[str] = set()
    for key, local_path in zip(paths, targets, strict=True):
        if key in seen:
            continue
        seen.add(key)
        await asyncio.to_thread(_ensure_downloaded, key, local_path, objects[key])
    return targets
