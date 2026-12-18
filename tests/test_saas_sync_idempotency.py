"""Bounded boto configs, timeout classification, and lost-ack idempotency for sync steps."""

from __future__ import annotations

import sys
from typing import Any
from unittest.mock import MagicMock

import pytest
from _durable_fakes import FakeClock, FakeDurableContext


def test_sync_boto_clients_use_bounded_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import _budget
    import _job_state
    import _reservation_ops

    configs: list[Any] = []
    boto3 = MagicMock()

    def record_client(_service: str, **kwargs: Any) -> Any:
        configs.append(kwargs.get("config"))
        return MagicMock()

    def record_resource(_service: str, **kwargs: Any) -> Any:
        configs.append(kwargs.get("config"))
        return MagicMock()

    boto3.client.side_effect = record_client
    boto3.resource.side_effect = record_resource
    monkeypatch.setitem(sys.modules, "boto3", boto3)
    monkeypatch.setattr(_reservation_ops, "_USAGE_TABLE", "usage-tbl")

    clock = FakeClock()
    clock.advance(900.0 - 130.0)  # 40s granted
    ctx = FakeDurableContext(clock=clock)

    _budget.run_sync_unit(ctx, "pub", lambda: _job_state._publish("j1", {"status": "done"}))
    _budget.run_sync_unit(ctx, "conv", lambda: _reservation_ops._convert_reservation("u1", "j1"))

    assert len(configs) >= 3
    for cfg in configs:
        assert cfg is not None
        assert cfg.retries.get("total_max_attempts") == 1
        assert cfg.connect_timeout + cfg.read_timeout <= 40.0


def test_boto_read_timeout_at_deadline_becomes_stage_timeout() -> None:
    import _budget
    from botocore.exceptions import ReadTimeoutError

    clock = FakeClock()
    clock.advance(900.0 - 130.0)  # 40s granted
    ctx = FakeDurableContext(clock=clock)

    def slow_timeout() -> None:
        clock.advance(45.0)
        raise ReadTimeoutError(endpoint_url="https://dynamodb.us-east-1.amazonaws.com")

    with pytest.raises(_budget.StageTimeoutError):
        _budget.run_sync_unit(ctx, "slow_write", slow_timeout)


def test_lost_ack_replay_of_publish_and_cleanup_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import _budget
    import _job_state
    import _reservation_ops
    from botocore.exceptions import ClientError

    s3_puts: list[tuple[str, str]] = []
    status_writes: list[str] = []
    tx_calls = 0
    job_state = {"job_id": "j1", "reservation_status": "claimed"}

    s3 = MagicMock()
    s3.put_object.side_effect = lambda **kw: s3_puts.append((kw["Key"], kw["Body"]))

    def fake_transact(**_kw: Any) -> None:
        nonlocal tx_calls
        tx_calls += 1
        if job_state["reservation_status"] == "released":
            raise ClientError(
                {
                    "Error": {"Code": "TransactionCanceledException"},
                    "CancellationReasons": [
                        {"Code": "ConditionalCheckFailed"},
                        {"Code": "None"},
                    ],
                },
                "TransactWriteItems",
            )
        job_state["reservation_status"] = "released"

    dynamo_client = MagicMock()
    dynamo_client.transact_write_items.side_effect = fake_transact

    table = MagicMock()
    table.get_item.side_effect = lambda **_kw: {"Item": dict(job_state)}
    table.update_item.side_effect = lambda **kw: status_writes.append(
        kw["ExpressionAttributeValues"][":st"]
    )
    dynamo_resource = MagicMock()
    dynamo_resource.Table.return_value = table

    boto3 = MagicMock()
    boto3.client.side_effect = lambda svc, **_kw: s3 if svc == "s3" else dynamo_client
    boto3.resource.return_value = dynamo_resource
    monkeypatch.setitem(sys.modules, "boto3", boto3)
    monkeypatch.setattr(_reservation_ops, "_USAGE_TABLE", "usage-tbl")

    for _ in range(2):
        _budget.run_sync_unit(
            FakeDurableContext(), "publish", lambda: _job_state._publish("j1", {"status": "done"})
        )
        _budget.run_sync_unit(
            FakeDurableContext(),
            "cleanup",
            lambda: _reservation_ops._cleanup_reservation("u1", "j1"),
        )

    assert len(s3_puts) == 2
    assert s3_puts[0] == s3_puts[1]
    assert status_writes == ["completed", "completed"]
    assert job_state["reservation_status"] == "released"
    assert tx_calls == 1


def test_download_verified_aborts_mid_stream_when_deadline_expires(tmp_path: Any) -> None:
    import _deadline
    import _upload_transfer

    from whitespace.timebox import TimeBoxExceeded

    clock = FakeClock()
    clock.advance(900.0 - 130.0)
    deadline = _deadline.Deadline(40.0, remaining_fn=lambda: clock.remaining() - 90.0)

    class _SlowBody:
        def iter_chunks(self, chunk_size: int = 1024) -> Any:
            yield b"abc"
            clock.advance(50.0)
            yield b"def"

        def close(self) -> None:
            pass

    s3 = MagicMock()
    s3.get_object.return_value = {"Body": _SlowBody(), "ETag": '"e1"'}
    local = str(tmp_path / "file.txt")
    with _deadline.use_deadline(deadline), pytest.raises(TimeBoxExceeded):
        _upload_transfer.download_verified(
            s3, "b", "k", local, {"size": 6, "etag": '"e1"', "version_id": ""}
        )
    assert list(tmp_path.iterdir()) == []
