"""Verified S3 upload streaming download and local cache cleanup."""

from __future__ import annotations

import contextlib
import logging
import os
import re
import uuid
from typing import Any

from _deadline import check_deadline

logger = logging.getLogger(__name__)

_CHUNK_BYTES = 1024 * 1024
_KEY_ID = re.compile(r"^[0-9a-f]{32}_")


class UploadPathError(ValueError):
    """A job named a file that is not one of the caller's uploads."""


class UploadSizeLimitError(UploadPathError):
    """The combined size of a job's uploaded files exceeds the function's storage limit."""


class UploadIdentityError(UploadPathError):
    """An uploaded object changed or did not match its verified identity and length."""


def refused_upload(key: str, reason: str) -> UploadIdentityError:
    """The error for an upload that cannot be used, with the name that the user gave the file."""
    name = _KEY_ID.sub("", key.rsplit("/", 1)[-1])
    return UploadIdentityError(f"The uploaded file {name} {reason}. Upload the documents again.")


def prune_unused_uploads(root_dir: str, keep: set[str]) -> None:
    """Remove cached upload files under ``root_dir`` that are not in ``keep``."""
    if not os.path.isdir(root_dir):
        return
    normalised_keep = {os.path.normpath(path) for path in keep}
    for root, _dirs, files in os.walk(root_dir):
        for name in files:
            path = os.path.normpath(os.path.join(root, name))
            if path not in normalised_keep:
                with contextlib.suppress(OSError):
                    os.remove(path)


def download_verified(
    s3: Any, bucket: str, key: str, local_path: str, meta: dict[str, Any]
) -> None:
    """Stream an S3 object verified against its preflight ETag, version, and byte length."""
    from botocore.exceptions import ClientError

    check_deadline()
    expected_size = int(meta["size"])
    expected_etag = str(meta.get("etag", ""))
    version_id = str(meta.get("version_id", ""))
    kwargs: dict[str, Any] = {"Bucket": bucket, "Key": key}
    if expected_etag:
        kwargs["IfMatch"] = expected_etag
    if version_id:
        kwargs["VersionId"] = version_id
    try:
        response = s3.get_object(**kwargs)
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if code == "PreconditionFailed" or status == 412:
            raise refused_upload(key, "changed after the run started") from exc
        raise
    body = response["Body"]
    tmp_path = f"{local_path}.{uuid.uuid4().hex}.part"
    written = 0
    try:
        got_etag = response.get("ETag")
        if expected_etag and isinstance(got_etag, str) and got_etag != expected_etag:
            raise refused_upload(key, "is not the version that was checked")
        with open(tmp_path, "wb") as handle:
            if hasattr(body, "iter_chunks"):
                chunks = body.iter_chunks(chunk_size=_CHUNK_BYTES)
            else:
                chunks = iter(lambda: body.read(_CHUNK_BYTES), b"")
            for chunk in chunks:
                check_deadline()
                if not chunk:
                    break
                written += len(chunk)
                if written > expected_size:
                    raise refused_upload(key, "is larger than when it was checked")
                handle.write(chunk)
        if written != expected_size:
            raise refused_upload(key, "could not be read to its end")
        os.replace(tmp_path, local_path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp_path)
        raise
    finally:
        try:
            body.close()
        except OSError:
            logger.debug("Ignoring stream close OSError for %s", key)
        except Exception:
            logger.warning("Unexpected error closing upload stream for %s", key, exc_info=True)
