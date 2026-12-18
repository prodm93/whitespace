"""Graphiti's embedder on Bedrock: Cohere Embed, up to 96 texts in one ``invoke_model`` call."""

from __future__ import annotations

import functools
import json
from collections.abc import Iterable
from typing import Any

from graphiti_core.embedder.client import EMBEDDING_DIM, EmbedderClient

from whitespace.graph._bedrock_calls import call_with_retry, invoke_model_json

DIMENSIONS = EMBEDDING_DIM
TEXTS_PER_CALL = 96
MAX_CHARS = 2048


class BedrockEmbedder(EmbedderClient):
    """Embeds texts with a Bedrock Cohere Embed model, many texts to one request.

    Every text is sent as ``search_document``, so stored texts and searches share one
    vector space. A text over ``MAX_CHARS`` characters is sent as its first ``MAX_CHARS``,
    since Bedrock refuses a longer one even with truncation on; the model then cuts a text
    still over its token limit at its end. A text that is empty after stripping is not sent;
    its vector is all zeros, which scores 0.0 against every other vector. The chunks of a
    long batch are sent one after another.
    """

    def __init__(self, client: Any, model_id: str) -> None:
        self._client = client
        self._model_id = model_id

    async def create(
        self, input_data: str | list[str] | Iterable[int] | Iterable[Iterable[int]]
    ) -> list[float]:
        """Return the vector of a text, or of the first text of a list of texts."""
        if isinstance(input_data, str):
            return (await self.create_batch([input_data]))[0]
        if (
            isinstance(input_data, list)
            and input_data
            and all(isinstance(item, str) for item in input_data)
        ):
            return (await self.create_batch([input_data[0]]))[0]
        raise TypeError("BedrockEmbedder takes text only")

    async def create_batch(self, input_data_list: list[str]) -> list[list[float]]:
        """Return one vector for each text, in the order of the input."""
        vectors: list[list[float]] = [[0.0] * DIMENSIONS for _ in input_data_list]
        sent = [index for index, text in enumerate(input_data_list) if text.strip()]
        for first in range(0, len(sent), TEXTS_PER_CALL):
            indexes = sent[first : first + TEXTS_PER_CALL]
            chunk = await self._embed([input_data_list[index] for index in indexes])
            for index, vector in zip(indexes, chunk, strict=True):
                vectors[index] = vector
        return vectors

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        cut = [text[:MAX_CHARS] for text in texts]
        payload = await call_with_retry(
            functools.partial(invoke_model_json, self._client),
            modelId=self._model_id,
            contentType="application/json",
            accept="application/json",
            body=json.dumps({"texts": cut, "input_type": "search_document", "truncate": "END"}),
        )
        embeddings = payload["embeddings"]
        if len(embeddings) != len(texts):
            raise ValueError(f"Bedrock gave {len(embeddings)} vectors for {len(texts)} texts")
        return [list(vector) for vector in embeddings]
