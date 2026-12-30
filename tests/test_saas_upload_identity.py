"""Upload object identity validation, bounded local filenames, and tier-limit alignment."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError


class _FakeS3:
    def __init__(self, objects: dict[str, tuple[bytes, str]]) -> None:
        self.objects = dict(objects)
        self.head_calls = 0
        self.get_calls = 0

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.head_calls += 1
        data, etag = self.objects[Key]
        return {"ContentLength": len(data), "ETag": etag}

    def get_object(
        self,
        *,
        Bucket: str,
        Key: str,
        IfMatch: str | None = None,
        VersionId: str | None = None,
    ) -> dict[str, Any]:
        self.get_calls += 1
        data, etag = self.objects[Key]
        if IfMatch is not None and IfMatch != etag:
            raise ClientError(
                {"Error": {"Code": "PreconditionFailed", "Message": "ETag mismatch"}},
                "GetObject",
            )
        return {"Body": io.BytesIO(data), "ContentLength": len(data), "ETag": etag}


def _install_s3(monkeypatch: Any, fake: _FakeS3) -> None:
    boto3 = MagicMock()
    boto3.client.return_value = fake
    monkeypatch.setitem(sys.modules, "boto3", boto3)


async def test_replaced_remote_object_is_revalidated_and_never_uses_stale_cache(
    monkeypatch: Any, tmp_path: Path
) -> None:
    import _uploads

    key = "uploads/u1/doc.pdf"
    fake = _FakeS3({key: (b"old", '"etag-1"')})
    _install_s3(monkeypatch, fake)
    monkeypatch.setattr(_uploads, "_TMP_ROOT", str(tmp_path))
    monkeypatch.setattr(_uploads, "MAX_TOTAL_UPLOAD_BYTES", 4)

    [first_local] = await _uploads.localise_paths([key], "u1")
    assert Path(first_local).read_bytes() == b"old"

    fake.objects[key] = (b"0123456789", '"etag-2"')
    with pytest.raises(_uploads.UploadSizeLimitError, match="storage limit"):
        await _uploads.localise_paths([key], "u1")

    monkeypatch.setattr(_uploads, "MAX_TOTAL_UPLOAD_BYTES", 100)
    [second_local] = await _uploads.localise_paths([key], "u1")
    assert Path(second_local).read_bytes() == b"0123456789"
    assert not Path(first_local).exists()


async def test_object_changed_between_preflight_and_download_is_rejected(
    monkeypatch: Any, tmp_path: Path
) -> None:
    import _uploads

    key = "uploads/u1/doc.pdf"
    fake = _FakeS3({key: (b"abc", '"etag-1"')})
    _install_s3(monkeypatch, fake)
    monkeypatch.setattr(_uploads, "_TMP_ROOT", str(tmp_path))

    checked = _uploads.check_upload_sizes([key], "u1")
    assert isinstance(checked, dict)
    fake.objects[key] = (b"replaced-bytes", '"etag-2"')

    with pytest.raises(_uploads.UploadPathError):
        await _uploads.localise_paths([key], "u1", manifest=checked["objects"])


async def test_long_accepted_upload_filename_localises_without_name_too_long(
    upload_url_handler: Any, monkeypatch: Any, tmp_path: Path
) -> None:
    import _uploads

    long_name = ("a" * 210) + ".pdf"
    event = {
        "requestContext": {"authorizer": {"lambda": {"user_id": "u1", "tier": "free"}}},
        "body": json.dumps({"filename": long_name, "file_size": 12}),
    }
    resp = upload_url_handler.handler(event, None)
    assert resp["statusCode"] == 200
    s3_key = json.loads(resp["body"])["s3_key"]

    fake = _FakeS3({s3_key: (b"%PDF-content", '"etag-long"')})
    _install_s3(monkeypatch, fake)
    monkeypatch.setattr(_uploads, "_TMP_ROOT", str(tmp_path))

    [local] = await _uploads.localise_paths([s3_key], "u1")

    assert Path(local).suffix == ".pdf"
    assert len(Path(local).name) <= 64
    assert Path(local).read_bytes() == b"%PDF-content"


def test_every_upload_tier_worst_case_fits_within_pipeline_storage_limit(
    upload_url_handler: Any,
) -> None:
    import _uploads

    for tier, limits in upload_url_handler._TIER_LIMITS.items():
        worst_case = limits["max_files"] * limits["max_bytes"]
        assert worst_case <= _uploads.MAX_TOTAL_UPLOAD_BYTES, (
            f"Tier {tier} allows {worst_case} bytes > {_uploads.MAX_TOTAL_UPLOAD_BYTES}"
        )


async def test_default_test_fixture_isolates_upload_cache_from_external_files(
    monkeypatch: Any, tmp_path: Path
) -> None:
    import _uploads

    assert _uploads._TMP_ROOT.startswith(str(tmp_path))
    external = tmp_path / "unrelated" / "sentinel.txt"
    external.parent.mkdir(parents=True)
    external.write_text("keep")

    key = "uploads/u1/doc.pdf"
    _install_s3(monkeypatch, _FakeS3({key: (b"abc", '"e1"')}))
    await _uploads.localise_paths([key], "u1")

    assert external.exists()


@pytest.mark.parametrize(
    "head",
    [{"ContentLength": 10}, {"ETag": '"e1"'}, {"ContentLength": True, "ETag": '"e1"'}],
)
def test_check_upload_sizes_rejects_missing_or_invalid_metadata(
    monkeypatch: Any, head: dict[str, Any]
) -> None:
    import _uploads

    boto3 = MagicMock()
    boto3.client.return_value.head_object.return_value = head
    monkeypatch.setitem(sys.modules, "boto3", boto3)

    with pytest.raises(_uploads.UploadIdentityError):
        _uploads.check_upload_sizes(["uploads/u1/doc.pdf"], "u1")


async def test_etag_mismatch_closes_s3_streaming_body(monkeypatch: Any, tmp_path: Path) -> None:
    import _uploads

    body = io.BytesIO(b"abc")
    boto3 = MagicMock()
    s3 = boto3.client.return_value
    s3.head_object.return_value = {"ContentLength": 3, "ETag": '"e1"'}
    s3.get_object.return_value = {"Body": body, "ContentLength": 3, "ETag": '"e2"'}
    monkeypatch.setitem(sys.modules, "boto3", boto3)
    monkeypatch.setattr(_uploads, "_TMP_ROOT", str(tmp_path))

    with pytest.raises(_uploads.UploadIdentityError, match="not the version that was checked"):
        await _uploads.localise_paths(["uploads/u1/doc.pdf"], "u1")

    assert body.closed
