"""Graphiti's embedder on Bedrock: Cohere Embed calls of up to 96 texts, in input order."""

from __future__ import annotations

import json
from typing import Any

import pytest
from _bedrock_fakes import StandInBedrock, StandInBody, client_error
from _runtime_helpers import record_waits
from botocore.exceptions import ReadTimeoutError

from whitespace.graph._bedrock_embedder import BedrockEmbedder

_MODEL = "cohere.embed-english-v3"
_VECTORS = {"one": [1.0, 0.0], "two": [0.0, 1.0], "three": [0.5, 0.5]}


def _texts(kwargs: dict[str, Any]) -> list[str]:
    return list(json.loads(kwargs["body"])["texts"])


def _vector(text: str) -> list[float]:
    return _VECTORS.get(text, [float(len(text)), 0.0])


def _by_text(kwargs: dict[str, Any]) -> dict[str, Any]:
    return {"embeddings": [_vector(text) for text in _texts(kwargs)]}


@pytest.mark.parametrize("given", [["one"], "one"], ids=["a list of one", "a text"])
async def test_one_text_makes_one_call_and_gives_its_vector(given: Any) -> None:
    client = StandInBedrock(_by_text)

    vector = await BedrockEmbedder(client, _MODEL).create(given)

    assert vector == [1.0, 0.0]
    assert len(client.calls) == 1
    operation, kwargs = client.calls[0]
    assert operation == "invoke_model"
    assert kwargs["modelId"] == _MODEL
    assert json.loads(kwargs["body"]) == {
        "texts": ["one"],
        "input_type": "search_document",
        "truncate": "END",
    }


async def test_input_that_is_not_text_is_refused() -> None:
    with pytest.raises(TypeError):
        await BedrockEmbedder(StandInBedrock(_by_text), _MODEL).create([1, 2, 3])


async def test_a_batch_is_one_call_and_gives_one_vector_for_each_text_in_order() -> None:
    client = StandInBedrock(_by_text)

    vectors = await BedrockEmbedder(client, _MODEL).create_batch(["one", "two", "three"])

    assert vectors == [[1.0, 0.0], [0.0, 1.0], [0.5, 0.5]]
    assert [_texts(kwargs) for _, kwargs in client.calls] == [["one", "two", "three"]]
    assert [body.closes for body in client.bodies] == [1]


async def test_a_batch_of_200_texts_is_sent_as_96_96_and_8_in_order() -> None:
    client = StandInBedrock(_by_text)
    texts = [f"text {index}" + "x" * index for index in range(200)]

    vectors = await BedrockEmbedder(client, _MODEL).create_batch(texts)

    sent = [_texts(kwargs) for _, kwargs in client.calls]
    assert [len(chunk) for chunk in sent] == [96, 96, 8]
    assert [text for chunk in sent for text in chunk] == texts
    assert vectors == [[float(len(text)), 0.0] for text in texts]


async def test_a_text_over_2048_characters_is_sent_as_its_first_2048() -> None:
    client = StandInBedrock(_by_text)
    long = "x" * 2047 + "\U0001f600" * 3

    vectors = await BedrockEmbedder(client, _MODEL).create_batch(["one", long])

    assert [_texts(kwargs) for _, kwargs in client.calls] == [["one", "x" * 2047 + "\U0001f600"]]
    assert vectors == [[1.0, 0.0], [2048.0, 0.0]]


async def test_an_empty_batch_makes_no_call() -> None:
    client = StandInBedrock(_by_text)

    assert await BedrockEmbedder(client, _MODEL).create_batch([]) == []
    assert client.calls == []


async def test_an_empty_text_gets_a_zero_vector_and_is_not_sent() -> None:
    client = StandInBedrock(_by_text)
    embedder = BedrockEmbedder(client, _MODEL)

    alone = await embedder.create("")
    batch = await embedder.create_batch(["one", "  ", "two"])

    assert alone == [0.0] * 1024
    assert batch == [[1.0, 0.0], [0.0] * 1024, [0.0, 1.0]]
    assert [_texts(kwargs) for _, kwargs in client.calls] == [["one", "two"]]


async def test_an_answer_with_the_wrong_number_of_vectors_raises() -> None:
    client = StandInBedrock({"embeddings": [[1.0, 0.0]]})

    with pytest.raises(ValueError, match="1 vectors for 2 texts"):
        await BedrockEmbedder(client, _MODEL).create_batch(["one", "two"])


async def test_a_throttled_call_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    record_waits(monkeypatch)
    client = StandInBedrock(client_error("ThrottlingException", "InvokeModel"), _by_text)

    assert await BedrockEmbedder(client, _MODEL).create("two") == [0.0, 1.0]
    assert len(client.calls) == 2


async def test_a_body_that_times_out_is_tried_again_and_both_are_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record_waits(monkeypatch)
    client = StandInBedrock(StandInBody(ReadTimeoutError(endpoint_url="https://x")), _by_text)

    assert await BedrockEmbedder(client, _MODEL).create("three") == [0.5, 0.5]
    assert len(client.calls) == 2
    assert [body.closes for body in client.bodies] == [1, 1]
