"""A checkpoints bucket fake with no list operation, and a step-cutting durable context."""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from typing import Any

from _durable_fakes import FakeDurableContext
from botocore.exceptions import ClientError


@dataclass
class FakeBucket:
    """Objects by key. Every get, head and put is logged as ``(operation, object name)``."""

    objects: dict[str, bytes] = field(default_factory=dict)
    log: list[tuple[str, str]] = field(default_factory=list)
    get_delay: float = 0.0
    missing_code: str = "404"

    def put_object(
        self,
        *,
        Bucket: str,  # noqa: N803
        Key: str,  # noqa: N803
        Body: bytes,  # noqa: N803
        IfNoneMatch: str | None = None,  # noqa: N803
    ) -> dict[str, Any]:
        if IfNoneMatch == "*" and Key in self.objects:
            raise ClientError(
                {"Error": {"Code": "PreconditionFailed", "Message": "already exists"}},
                "PutObject",
            )
        self.log.append(("put", Key.rsplit("/", 1)[1]))
        self.objects[Key] = Body
        return {}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        if Key not in self.objects:
            raise ClientError(
                {"Error": {"Code": self.missing_code, "Message": "Missing"}},
                "HeadObject",
            )
        self.log.append(("head", Key.rsplit("/", 1)[1]))
        return {"ContentLength": len(self.objects[Key])}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        if self.get_delay:
            import time

            time.sleep(self.get_delay)
        self.log.append(("get", Key.rsplit("/", 1)[1]))
        return {"Body": io.BytesIO(self.objects[Key])}

    def names(self, operation: str) -> list[str]:
        return [name for op, name in self.log if op == operation]


def install_bucket(monkeypatch: Any, bucket: FakeBucket) -> None:
    import _stage_state

    monkeypatch.setenv("CHECKPOINTS_BUCKET", "checkpoints")
    monkeypatch.setattr(_stage_state, "_client", lambda: bucket)


class CuttingContext(FakeDurableContext):
    """Logs each step's bucket operations. A step named in ``cut`` runs once with its result
    thrown away (the invocation ended after its writes), then runs again."""

    def __init__(self, bucket: FakeBucket, cut: set[str] | None = None) -> None:
        super().__init__()
        self.bucket = bucket
        self.cut = set(cut or ())
        self.ops: list[tuple[str, list[tuple[str, str]]]] = []

    def step(self, fn: Any, *, name: str, config: Any = None) -> Any:
        if name in self.cut and name not in self._journal:
            self.cut.discard(name)
            before = len(self.bucket.log)
            fn(None)
            self.ops.append((name, self.bucket.log[before:]))
        before = len(self.bucket.log)
        result = super().step(fn, name=name, config=config)
        self.ops.append((name, self.bucket.log[before:]))
        return result

    def of(self, name: str) -> list[list[tuple[str, str]]]:
        return [ops for step, ops in self.ops if step == name]
