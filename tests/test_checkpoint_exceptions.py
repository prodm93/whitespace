"""Only storage service errors can signal missing or already committed checkpoints."""

from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError


@pytest.mark.parametrize("status", [403, 404, 412])
@pytest.mark.parametrize("service", [True, False])
async def test_checkpoint_error_identity(
    monkeypatch: pytest.MonkeyPatch, status: int, service: bool
) -> None:
    import _stage_state as state

    response = {"Error": {"Code": str(status)}, "ResponseMetadata": {"HTTPStatusCode": status}}
    error: Exception
    if service:
        error = ClientError(response, "HeadObject" if status != 412 else "PutObject")
    else:
        error = RuntimeError("unrelated")
        error.response = response  # type: ignore[attr-defined]
    monkeypatch.setattr(state, "current_owner", lambda: "owner")
    monkeypatch.setenv("CHECKPOINTS_BUCKET", "local")
    monkeypatch.setattr(
        state,
        "_client",
        lambda: Mock(head_object=Mock(side_effect=error), put_object=Mock(side_effect=error)),
    )
    operation = (
        state.save_stage("j", "prepared", {})
        if status == 412
        else state.stage_exists("j", "prepared")
    )
    if service:
        assert await operation is False
    else:
        with pytest.raises(RuntimeError, match="unrelated"):
            await operation
