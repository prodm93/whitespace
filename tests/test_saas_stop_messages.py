"""What the user reads when the cloud job stops: what happened, and what to do next."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Any

import pytest
from _durable_fakes import FakeClock, FakeDurableContext
from _saas_helpers import fake_runtime

AGAIN = "Try again; if this happens again, report it as a fault."
UPLOAD_AGAIN = "Upload the documents again."
_KEY = f"uploads/u1/{'0a' * 16}_my_cv.pdf"
_META = {"size": 3, "etag": '"e1"', "version_id": ""}


@pytest.fixture(autouse=True)
def _runtime(monkeypatch: Any, request: Any) -> None:
    fake_runtime(monkeypatch, request)


def test_a_step_that_takes_too_long_says_so() -> None:
    from _budget import StageTimeoutError, run_unit

    async def slow(_deadline: Any) -> dict[str, Any]:
        await asyncio.sleep(5)
        return {}

    with pytest.raises(StageTimeoutError) as stopped:
        run_unit(FakeDurableContext(), "gap_ontology", slow, floor=0, cap=0.05)

    assert str(stopped.value) == (f"The step 'gap_ontology' took too long and was stopped. {AGAIN}")


def test_a_step_that_never_gets_enough_time_says_so() -> None:
    from _budget import HandoverError, run_unit

    async def never(_deadline: Any) -> dict[str, Any]:
        raise AssertionError("it must not start")

    with pytest.raises(HandoverError) as stopped:
        run_unit(FakeDurableContext(clock=FakeClock()), "gap_finish", never, floor=10_000)

    assert str(stopped.value).startswith("The step 'gap_finish' could not start in the time")
    assert str(stopped.value).endswith(AGAIN)


@pytest.mark.parametrize(
    ("moves", "text"),
    [
        (False, "The step 'gap_dedup' stopped making progress"),
        (True, "The step 'gap_dedup' did not end"),
    ],
)
def test_a_step_in_parts_that_never_ends_says_so(
    monkeypatch: pytest.MonkeyPatch, moves: bool, text: str
) -> None:
    import _budget

    monkeypatch.setattr(_budget, "MAX_SLICES", 4)

    async def part(before: dict[str, Any] | None, _deadline: Any) -> dict[str, Any]:
        given = before["next"] if before else 0
        return {"done": False, "next": given + int(moves), "name": None}

    with pytest.raises(_budget.NoProgressError) as stopped:
        _budget.run_slices(FakeDurableContext(clock=FakeClock()), "gap_dedup", part)

    assert str(stopped.value).startswith(text)
    assert str(stopped.value).endswith(AGAIN)


def _download(tmp_path: Path, meta: dict[str, Any], response: Any) -> str:
    from _upload_transfer import UploadIdentityError, download_verified

    class Storage:
        def get_object(self, **_: Any) -> Any:
            if isinstance(response, Exception):
                raise response
            return response

    with pytest.raises(UploadIdentityError) as stopped:
        download_verified(Storage(), "bucket", _KEY, str(tmp_path / "file.pdf"), meta)
    return str(stopped.value)


def test_a_changed_upload_is_named_as_the_user_knows_it(tmp_path: Path) -> None:
    from botocore.exceptions import ClientError

    changed = ClientError({"Error": {"Code": "PreconditionFailed"}}, "GetObject")
    texts = [
        _download(tmp_path, _META, changed),
        _download(tmp_path, _META, {"Body": io.BytesIO(b"abc"), "ETag": '"e2"'}),
        _download(tmp_path, _META, {"Body": io.BytesIO(b"abcd"), "ETag": '"e1"'}),
        _download(tmp_path, _META, {"Body": io.BytesIO(b"ab"), "ETag": '"e1"'}),
    ]

    for text in texts:
        assert text.startswith("The uploaded file my_cv.pdf ")
        assert text.endswith(UPLOAD_AGAIN)
        assert "uploads/" not in text and "0a0a" not in text


@pytest.mark.parametrize("head", [{"ContentLength": None}, {"ContentLength": 3, "ETag": None}])
def test_an_upload_that_cannot_be_checked_is_named(
    monkeypatch: pytest.MonkeyPatch, head: dict[str, Any]
) -> None:
    import boto3
    from _uploads import UploadIdentityError, check_upload_sizes

    class Storage:
        def head_object(self, **_: Any) -> dict[str, Any]:
            return head

    monkeypatch.setattr(boto3, "client", lambda *_, **__: Storage())

    with pytest.raises(UploadIdentityError) as stopped:
        check_upload_sizes([_KEY], "u1")

    assert str(stopped.value).startswith("The uploaded file my_cv.pdf ")
    assert str(stopped.value).endswith(UPLOAD_AGAIN)


def test_too_much_data_says_how_to_use_less() -> None:
    from _gap_actions import too_many_items
    from _uploads import MAX_TOTAL_UPLOAD_BYTES, UploadSizeLimitError, _enforce_total_limit

    with pytest.raises(UploadSizeLimitError, match="Upload fewer or smaller files"):
        _enforce_total_limit(MAX_TOTAL_UPLOAD_BYTES + 1)

    text = str(too_many_items(8001))
    assert "8001" in text and "8000" in text
    assert text.endswith(
        "start fresh from the gap results to leave out the findings of earlier runs."
    )
