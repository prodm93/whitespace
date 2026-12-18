"""JSON is native graph input and cannot be extracted as a profile."""

import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _enqueue_helpers import _auth_event, _fake_boto3, _patch, enqueue_handler
from fastapi import HTTPException, UploadFile
from graphiti_core.nodes import EpisodeType

from whitespace.agents._graph_episode_source import EpisodeSource
from whitespace.api.routes.ingest import trigger_ingest
from whitespace.tools.document_loader import DocumentLoader


async def _episode(path: str) -> None:
    body, kind, _ = await EpisodeSource(DocumentLoader()).read(path)
    assert kind == EpisodeType.json
    assert json.loads(body) == {"patent": 1}


@pytest.mark.parametrize("filename", ["patents.json", "patents.JSON"])
async def test_domain_json(
    upload_url_handler: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, filename: str
) -> None:
    import _uploads

    event = _auth_event("u1", "free", dict(filename=filename, file_size=12, document_kind="domain"))
    response = upload_url_handler.handler(event, None)
    assert response["statusCode"] == 200
    key = json.loads(response["body"])["s3_key"]
    aws = _fake_boto3()
    _patch(monkeypatch, aws)
    event = _auth_event("u1", "free", dict(intent="Analyse", doc_paths=[key]))
    assert enqueue_handler.handler(event, None)["statusCode"] == 200
    message = json.loads(aws.client.return_value.send_message.call_args.kwargs["MessageBody"])
    monkeypatch.setattr(_uploads, "_TMP_ROOT", str(tmp_path))
    monkeypatch.setattr(
        _uploads, "_ensure_downloaded", lambda k, p, m: Path(p).write_bytes(b'{"patent":1}')
    )
    paths = await _uploads.localise_paths(
        message["payload"]["doc_paths"], "u1", manifest={key: {"size": 12, "etag": "test"}}
    )
    await _episode(paths[0])


@pytest.mark.parametrize("kind", ["profile", "other", None, []])
def test_json_requires_domain(
    kind: Any, upload_url_handler: Any, _mock_boto3: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = dict(filename="patents.json", file_size=12, document_kind=kind)
    result = upload_url_handler.handler(_auth_event("u1", "free", body), None)
    assert result["statusCode"] == 400
    _mock_boto3.client.assert_not_called()
    aws = _fake_boto3()
    _patch(monkeypatch, aws)
    event = _auth_event(
        "u1", "free", dict(intent="Analyse", profile_paths=["uploads/u1/patents.JSON"])
    )
    denied = enqueue_handler.handler(event, None)
    assert denied["statusCode"] == 400
    assert json.loads(result["body"]) == json.loads(denied["body"])
    aws.resource.assert_not_called()
    aws.client.assert_not_called()


async def test_local_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    queue = SimpleNamespace(enqueue=AsyncMock(return_value="j"))
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(queue=queue)))
    doc = UploadFile(BytesIO(b'{"patent":1}'), filename="patents.JSON")

    async def submit(profile: list[UploadFile], domain: list[UploadFile]) -> None:
        await trigger_ingest(
            req, "solar", None, False, profile, domain, SimpleNamespace(user_id="u")
        )

    with pytest.raises(HTTPException) as error:
        await submit([doc], [])
    assert error.value.status_code == 422
    queue.enqueue.assert_not_called()
    assert not list(tmp_path.iterdir())
    await submit([], [doc])
    await _episode(queue.enqueue.await_args.args[1]["domain_paths"][0])
