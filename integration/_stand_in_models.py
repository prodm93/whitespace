"""Fixed answers in place of the three model services, so that the run needs no credentials.

A line ``Source | RELATION | Target | sentence`` in a document is one fact, and its two names
are the entities.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from typing import Any

from graphiti_core.cross_encoder.client import CrossEncoderClient
from graphiti_core.embedder.client import EmbedderClient
from graphiti_core.llm_client.client import LLMClient
from graphiti_core.llm_client.config import LLMConfig

_CURRENT = re.compile(r"<(TEXT|CURRENT[ _]MESSAGES?)>\n(.*?)\n</\1>", re.DOTALL)
_FACT = re.compile(r"([^|\n]+?) \| ([A-Z_]+) \| ([^|\n]+?) \| ([^|\n]+)")
_DIMENSIONS = 64


def _block(prompt: str, tag: str) -> Any:
    found = re.search(rf"<{tag}>\n(.*?)\n</{tag}>", prompt, re.DOTALL)
    return json.loads(found.group(1)) if found else []


class StandInLLM(LLMClient):
    """Reads the facts that are written in the text. ``hold`` and ``fail_on`` disturb a call."""

    def __init__(self, config: LLMConfig | None = None, client: Any = None) -> None:
        super().__init__(config)
        self.hold: asyncio.Event | None = None
        self.held = asyncio.Event()
        self.fail_on: str | None = None

    async def _generate_response(
        self, messages: list[Any], response_model: Any = None, *_a: Any, **_kw: Any
    ) -> dict[str, Any]:
        prompt = messages[-1].content
        if self.hold is not None:
            self.held.set()
            await self.hold.wait()
        if self.fail_on is not None and self.fail_on in prompt:
            raise ValueError("The stand-in model refused this text")
        return self._answer(getattr(response_model, "__name__", ""), prompt)

    def _answer(self, wanted: str, prompt: str) -> dict[str, Any]:
        current = _CURRENT.search(prompt)
        facts = _FACT.findall(current.group(2)) if current else []
        names = dict.fromkeys(name.strip() for s, _, t, _ in facts for name in (s, t))
        entities = [{"name": name, "entity_type_id": 0, "episode_indices": [0]} for name in names]
        edges = [
            {
                "source_entity_name": source.strip(),
                "target_entity_name": target.strip(),
                "relation_type": relation,
                "fact": sentence.strip(),
                "episode_indices": [0],
            }
            for source, relation, target, sentence in facts
        ]
        if wanted == "NodeResolutions":
            new = _block(prompt, "ENTITIES")
            return {
                "entity_resolutions": [
                    {"id": n, "name": node["name"], "duplicate_candidate_id": -1}
                    for n, node in enumerate(new)
                ]
            }
        if wanted == "BatchEdgeTimestamps":
            return {"timestamps": [{} for _ in _block(prompt, "FACTS")]}
        return {
            "extracted_entities": entities,
            "edges": edges,
            "duplicate_facts": [],
            "contradicted_facts": [],
            "summaries": [],
            "summary": "",
        }


class StandInEmbedder(EmbedderClient):
    """One count for each word, so that texts that share words are near each other."""

    def __init__(self, config: Any = None, client: Any = None) -> None:
        self.calls = 0

    async def create(self, input_data: Any) -> list[float]:
        self.calls += 1
        text = input_data if isinstance(input_data, str) else " ".join(map(str, input_data))
        vector = [0.01] * _DIMENSIONS
        for word in re.findall(r"\w+", text.lower()):
            vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % _DIMENSIONS] += 1.0
        return vector

    async def create_batch(self, input_data_list: list[str]) -> list[list[float]]:
        return [await self.create(text) for text in input_data_list]


class StandInReranker(CrossEncoderClient):
    def __init__(self, config: Any = None, client: Any = None) -> None:
        pass

    async def rank(self, query: str, passages: list[str]) -> list[tuple[str, float]]:
        return [(passage, 1.0) for passage in passages]
