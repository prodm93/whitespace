"""Both public SaaS boundaries enforce the formats supported by each reader."""

import json
from typing import Any

import pytest
from _enqueue_helpers import _auth_event, _fake_boto3, _patch, enqueue_handler

from whitespace._document_formats import DOMAIN_EXTENSIONS, PROFILE_EXTENSIONS
from whitespace.tools.document_loader import _LOADERS


@pytest.mark.parametrize("name", ["cv.rtf", "cv", "cv.pdf.exe", "folder/cv.zip", ".pdf"])
def test_unsupported_name_never_claims_a_slot(
    name: str, upload_url_handler: Any, _mock_boto3: Any
) -> None:
    event = _auth_event("u1", "free", {"filename": name, "file_size": 123})
    response = upload_url_handler.handler(event, None)
    assert response["statusCode"] == 400
    _mock_boto3.client.assert_not_called()


@pytest.mark.parametrize("field", ["profile_paths", "doc_paths"])
def test_bad_key_before_enqueue(monkeypatch: pytest.MonkeyPatch, field: str) -> None:
    client = _fake_boto3()
    _patch(monkeypatch, client)
    event = _auth_event(
        "u1", "free", {"intent": "Analyse", field: ["uploads/u1/good.pdf", "uploads/u1/bad.rtf"]}
    )
    assert enqueue_handler.handler(event, None)["statusCode"] == 400
    client.resource.assert_not_called()
    client.client.assert_not_called()


@pytest.mark.parametrize("ext", sorted(_LOADERS))
def test_loaded_formats_can_be_enqueued(
    ext: str, monkeypatch: pytest.MonkeyPatch, upload_url_handler: Any
) -> None:
    assert set(_LOADERS) == PROFILE_EXTENSIONS
    assert set(_LOADERS) | {".json"} == DOMAIN_EXTENSIONS
    event = _auth_event("u1", "free", {"filename": "folder/file" + ext.upper(), "file_size": 123})
    response = upload_url_handler.handler(event, None)
    assert response["statusCode"] == 200
    key = json.loads(response["body"])["s3_key"]
    client = _fake_boto3()
    _patch(monkeypatch, client)
    event = _auth_event("u1", "free", {"intent": "Analyse", "profile_paths": [key]})
    assert enqueue_handler.handler(event, None)["statusCode"] == 200
