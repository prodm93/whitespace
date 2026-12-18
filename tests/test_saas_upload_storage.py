"""Aggregate upload size checks match the pipeline Lambda's provisioned /tmp storage."""

from __future__ import annotations

import io
import re
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

_PIPELINE_TF = (
    Path(__file__).resolve().parent.parent
    / "deploy"
    / "aws"
    / "terraform"
    / "modules"
    / "lambda"
    / "pipeline.tf"
)
_MIB = 1024 * 1024


def _mock_s3(monkeypatch: Any, sizes: dict[str, int]) -> MagicMock:
    boto3 = MagicMock()
    s3 = boto3.client.return_value
    s3.head_object.side_effect = lambda *, Bucket, Key: {
        "ContentLength": sizes[Key],
        "ETag": f'"{Key}"',
    }
    s3.get_object.side_effect = lambda *, Bucket, Key, **_kw: {
        "Body": io.BytesIO(b"x" * sizes[Key]),
        "ETag": f'"{Key}"',
    }
    monkeypatch.setitem(sys.modules, "boto3", boto3)
    return s3


async def test_three_180_mib_standard_files_fit_and_download(
    monkeypatch: Any, tmp_path: Path
) -> None:
    import _uploads

    keys = [f"uploads/u1/doc{i}.pdf" for i in range(3)]
    _mock_s3(monkeypatch, dict.fromkeys(keys, 180 * _MIB))
    monkeypatch.setattr(_uploads, "_TMP_ROOT", str(tmp_path), raising=False)
    downloaded: list[str] = []

    def _fake_download(_s3: Any, key: str, local_path: str, _meta: dict[str, Any]) -> None:
        downloaded.append(key)
        Path(local_path).write_bytes(b"ok")

    monkeypatch.setattr(_uploads, "_download_verified", _fake_download)

    local = await _uploads.localise_paths(keys, "u1")

    assert len(local) == 3
    assert downloaded == keys


async def test_aggregate_uploads_above_limit_fail_before_any_download(
    monkeypatch: Any, tmp_path: Path
) -> None:
    import _uploads

    keys = [f"uploads/u1/big{i}.pdf" for i in range(3)]
    s3 = _mock_s3(monkeypatch, dict.fromkeys(keys, 800 * _MIB))
    monkeypatch.setattr(_uploads, "_TMP_ROOT", str(tmp_path), raising=False)

    with pytest.raises(_uploads.UploadSizeLimitError, match="storage limit"):
        await _uploads.localise_paths(keys, "u1")

    assert s3.get_object.call_count == 0


async def test_duplicate_upload_keys_are_counted_once(monkeypatch: Any, tmp_path: Path) -> None:
    import _uploads

    key = "uploads/u1/shared.pdf"
    s3 = _mock_s3(monkeypatch, {key: 1500 * _MIB})
    monkeypatch.setattr(_uploads, "_TMP_ROOT", str(tmp_path), raising=False)
    monkeypatch.setattr(
        _uploads,
        "_download_verified",
        lambda _s3, _key, local_path, _meta: Path(local_path).write_bytes(b"ok"),
    )

    local = await _uploads.localise_paths([key, key], "u1")

    assert len(local) == 2
    assert s3.head_object.call_count == 1


def test_pipeline_lambda_provisions_ephemeral_storage_above_aggregate_limit() -> None:
    import _uploads

    tf = _PIPELINE_TF.read_text()
    match = re.search(r"ephemeral_storage\s*\{\s*size\s*=\s*(\d+)\s*\}", tf)
    assert match is not None, "pipeline_orchestrator must configure ephemeral_storage"
    provisioned_mb = int(match.group(1))
    limit_mib = _uploads.MAX_TOTAL_UPLOAD_BYTES // _MIB
    assert 2000 <= limit_mib < provisioned_mb <= 10240


async def test_localise_paths_prunes_stale_files_from_prior_jobs(
    monkeypatch: Any, tmp_path: Path
) -> None:
    import _uploads

    stale_dir = tmp_path / "other_user"
    stale_dir.mkdir(parents=True)
    stale_file = stale_dir / "old_upload.pdf"
    stale_file.write_bytes(b"stale")
    key = "uploads/u1/fresh.pdf"
    _mock_s3(monkeypatch, {key: 1024})
    monkeypatch.setattr(_uploads, "_TMP_ROOT", str(tmp_path))

    await _uploads.localise_paths([key], "u1")

    assert not stale_file.exists()


def test_split_profile_and_domain_uploads_over_limit_fail_before_extract_profile(
    monkeypatch: Any, request: Any, tmp_path: Path
) -> None:
    import _failure
    import _uploads
    import handler
    from _saas_helpers import FakeDurableContext, FakePipeline, FakeStore, _evt, install_runtime

    p_key, d_key = "uploads/u1/profile.pdf", "uploads/u1/domain.pdf"
    s3 = _mock_s3(monkeypatch, {p_key: 1500 * _MIB, d_key: 1500 * _MIB})
    monkeypatch.setattr(_uploads, "_TMP_ROOT", str(tmp_path))
    install_runtime(monkeypatch, FakePipeline(), FakeStore(), request)
    open_run = MagicMock()
    cleanup = MagicMock()
    set_status = MagicMock()
    monkeypatch.setattr(handler, "open_run", open_run)
    monkeypatch.setattr(handler, "_validate_and_start", lambda _jid, _uid: "required")
    monkeypatch.setattr(handler, "_validate_usage_config", lambda: None)
    monkeypatch.setattr(_failure, "_cleanup_reservation", cleanup)
    monkeypatch.setattr(_failure, "_set_status", set_status)
    ctx = FakeDurableContext()

    with pytest.raises(_uploads.UploadSizeLimitError, match="storage limit"):
        handler.handler(
            _evt("j-big", "Run", user_id="u1", profile_paths=[p_key], doc_paths=[d_key]), ctx
        )

    open_run.assert_not_called()
    assert s3.get_object.call_count == 0
    assert "extract_profile" not in ctx.step_calls
    cleanup.assert_called_once_with("u1", "j-big")
