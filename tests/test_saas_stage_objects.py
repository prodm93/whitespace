"""Stage objects of one user and job, and the gap actions that read them."""

from __future__ import annotations

from typing import Any

import pytest
from _saas_helpers import FakePipeline, FakeStore, install_runtime
from _saas_stage_fakes import FakeBucket, FakeGapStages, install_bucket


@pytest.fixture()
def bucket(monkeypatch: Any, request: Any) -> FakeBucket:
    import _runtime

    fake = FakePipeline()
    fake.gap_stages = FakeGapStages()
    install_runtime(monkeypatch, fake, FakeStore(), request)
    bucket = FakeBucket()
    install_bucket(monkeypatch, bucket)
    _runtime.run(_runtime.open_run("u1"))
    return bucket


def test_a_stage_object_is_named_for_its_user_and_another_user_cannot_read_it(
    bucket: FakeBucket,
) -> None:
    import _runtime
    from _stage_state import load_stage, save_stage

    _runtime.run(save_stage("job-1", "prepared", {"domain": "AI"}))
    _runtime.run(_runtime.open_run("u2"))

    assert list(bucket.objects) == ["stage-state/u1/job-1/stage-prepared.json"]
    with pytest.raises(KeyError):
        _runtime.run(load_stage("job-1", "prepared"))


def test_an_unknown_stage_is_refused_and_nothing_is_written(bucket: FakeBucket) -> None:
    import _runtime
    from _stage_state import save_stage

    with pytest.raises(ValueError, match="Unknown stage 'searchd'"):
        _runtime.run(save_stage("job-1", "searchd", {"domain": "AI"}))

    assert bucket.objects == {}


class _KeepingBucket(FakeBucket):
    """Keeps every body it gave out, so a test can see whether it was closed."""

    def __init__(self) -> None:
        super().__init__()
        self.bodies: list[Any] = []

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        answer = super().get_object(Bucket=Bucket, Key=Key)
        self.bodies.append(answer["Body"])
        return answer


def test_every_read_closes_the_body_it_got(bucket: FakeBucket, monkeypatch: Any) -> None:
    import _runtime
    from _stage_state import load_cache, load_stage, save_stage, save_vectors

    keeping = _KeepingBucket()
    install_bucket(monkeypatch, keeping)
    _runtime.run(save_stage("job-1", "prepared", {"domain": "AI"}))
    name = _runtime.run(save_vectors("job-1", "history", 0, 1, {"h1": [1.0, 0.0]}))

    _runtime.run(load_stage("job-1", "prepared"))
    _runtime.run(load_cache("job-1", [name]))

    assert len(keeping.bodies) == 2
    assert all(body.closed for body in keeping.bodies)


def test_an_embed_slice_starts_at_the_cursor_of_the_slice_before(bucket: FakeBucket) -> None:
    import _runtime
    from _budget import Deadline
    from _gap_actions import _gap_embed_action
    from _stage_state import save_stage

    stages = _runtime.get_pipeline().gap_stages
    _runtime.run(save_stage("job-1", "prepared", {"embed_texts": ["h1", "h2"]}))
    before = {"done": False, "next": 1, "name": "vectors-history-0-1.json"}

    result = _runtime.run(_gap_embed_action("job-1", "history", "prepared", before, Deadline(600)))

    assert stages.embed_starts == [1]
    assert result["done"] is True
    assert result["next"] == 2
    assert result["failed"] is False
    assert result["name"].startswith("vectors-history-1-2-")
    assert result["name"].endswith(".json")


@pytest.mark.parametrize("step", ["ontology", "build"])
def test_the_ontology_and_build_steps_download_the_jobs_files_again(
    bucket: FakeBucket, monkeypatch: Any, step: str
) -> None:
    import _gap_actions
    import _runtime
    from _budget import Deadline
    from _gap_actions import _gap_build_action, _gap_ontology_action
    from _stage_state import save_stage

    downloads: list[tuple[list[str], str]] = []

    async def local(paths: list[str], owner: str, **_kw: Any) -> list[str]:
        downloads.append((list(paths), owner))
        return paths

    monkeypatch.setattr(_gap_actions, "localise_paths", local)
    keys = ["uploads/u1/cv.pdf", "uploads/u1/paper.pdf"]
    source = "deduped" if step == "ontology" else "ontology"
    _runtime.run(save_stage("job-1", source, {"upload_keys": keys}))

    if step == "ontology":
        _runtime.run(_gap_ontology_action("job-1", Deadline(600)))
    else:
        _runtime.run(_gap_build_action("job-1", 0, 1, Deadline(600)))

    assert downloads == [(keys, "u1")]


def test_a_text_in_two_vector_objects_keeps_the_vector_of_the_later_name(
    bucket: FakeBucket,
) -> None:
    import _runtime
    from _stage_state import load_cache, save_vectors

    history = _runtime.run(save_vectors("job-1", "history", 0, 1, {"heat": [1.0, 0.0]}))
    findings = _runtime.run(save_vectors("job-1", "findings", 0, 1, {"heat": [0.0, 1.0]}))

    in_order = _runtime.run(load_cache("job-1", [history, findings]))
    reversed_order = _runtime.run(load_cache("job-1", [findings, history]))

    assert in_order.get("heat") == [0.0, 1.0]
    assert reversed_order.get("heat") == [1.0, 0.0]
