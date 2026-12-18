"""Serialized size checks for every journal step."""

import json

from _durable_fakes import FakeDurableContext

_MAX_STEP_BYTES = 32_000


def _assert_steps_bounded(ctx: FakeDurableContext) -> None:
    for step_name, payload in ctx._journal.items():
        for ensure_ascii in (False, True):
            raw = json.dumps(payload, ensure_ascii=ensure_ascii).encode("utf-8")
            assert len(raw) <= _MAX_STEP_BYTES, (
                f"{step_name} (ascii={ensure_ascii}) serialized to {len(raw)} bytes"
            )
