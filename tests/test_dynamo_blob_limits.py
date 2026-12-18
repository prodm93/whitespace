"""Bounded DynamoDB run/discard blobs, Query-only runs_reader, and losing chunk reclamation."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from _completion_helpers import install_bounded_dynamo
from botocore.exceptions import ClientError

from whitespace.schemas.gap import UnmetNeed
from whitespace.store.base import GapRun


def _cjk_need(idx: int, chars: int = 10500) -> UnmetNeed:
    return UnmetNeed(
        title=f"課題-{idx}",
        description="熱伝導解析" * (chars // 5),
        current_state="現状",
        why_unmet="未解決",
    )


async def test_competing_chunked_completion_saves_reclaim_losing_blob_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, table = install_bounded_dynamo(monkeypatch)
    p1 = {"run_id": "race-1", "payload": "A" * 300_000}
    p2 = {"run_id": "race-1", "payload": "B" * 300_000}

    first = await store.save_run_completion("race-1", "gap", p1)
    second = await store.save_run_completion("race-1", "gap", p2)

    assert first == p1
    assert second == p1
    blob_pks = {item["pk"] for item in table.items if "#BLOB#" in str(item["pk"])}
    assert len(blob_pks) == 1


async def test_put_indexed_run_replay_error_preserves_live_committed_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, table = install_bounded_dynamo(monkeypatch)
    run = GapRun(
        run_id="gap-replay",
        timestamp=datetime(2026, 12, 17, 10, 0, tzinfo=UTC),
        domain="solar",
        needs=[_cjk_need(i, chars=10500) for i in range(14)],
    )
    await store.save_gap_run(run)

    orig_put = table.put_item

    def _fail_on_index(*, Item: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        if "#INDEX" in str(Item.get("pk", "")):
            raise TimeoutError("transient index read/write timeout")
        return orig_put(Item=Item, **kwargs)

    monkeypatch.setattr(table, "put_item", _fail_on_index)
    with pytest.raises(TimeoutError):
        await store.save_gap_run(run)

    monkeypatch.setattr(table, "put_item", orig_put)
    loaded = await store.get_gap_run("gap-replay")
    assert loaded is not None
    assert len(loaded.needs) == 14


async def test_save_completion_ambiguous_post_commit_timeout_preserves_blob_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, table = install_bounded_dynamo(monkeypatch)
    first_payload = {"run_id": "ambig-1", "payload": "A" * 300_000}
    retry_payload = {"run_id": "ambig-1", "payload": "B" * 300_000}
    orig_put = table.put_item

    def _commit_then_timeout(*, Item: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        orig_put(Item=Item, **kwargs)
        if "#COMPLETION#" in str(Item.get("pk", "")) and "#BLOB#" not in str(Item.get("pk", "")):
            raise TimeoutError("response lost after server commit")
        return {}

    monkeypatch.setattr(table, "put_item", _commit_then_timeout)
    with pytest.raises(TimeoutError):
        await store.save_run_completion("ambig-1", "gap", first_payload)

    monkeypatch.setattr(table, "put_item", orig_put)
    recovered = await store.get_run_completion("ambig-1", "gap")
    assert recovered == first_payload

    retried = await store.save_run_completion("ambig-1", "gap", retry_payload)
    assert retried == first_payload
    blob_pks = {item["pk"] for item in table.items if "#BLOB#" in str(item["pk"])}
    assert len(blob_pks) == 1


async def test_save_completion_confirmed_4xx_rejection_reclaims_blob_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, table = install_bounded_dynamo(monkeypatch)
    orig_put = table.put_item

    def _reject_pointer(*, Item: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        if "#COMPLETION#" in str(Item.get("pk", "")) and "#BLOB#" not in str(Item.get("pk", "")):
            raise ClientError(
                {
                    "Error": {"Code": "ValidationException", "Message": "invalid"},
                    "ResponseMetadata": {"HTTPStatusCode": 400},
                },
                "PutItem",
            )
        return orig_put(Item=Item, **kwargs)

    monkeypatch.setattr(table, "put_item", _reject_pointer)
    payload = {"run_id": "rej-1", "payload": "C" * 300_000}
    with pytest.raises(ClientError):
        await store.save_run_completion("rej-1", "gap", payload)

    blob_pks = {item["pk"] for item in table.items if "#BLOB#" in str(item["pk"])}
    assert blob_pks == set()
