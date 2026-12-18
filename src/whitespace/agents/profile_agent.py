"""Extracts a structured professional profile from uploaded documents."""

from __future__ import annotations

import contextlib
import json
import logging
import time
from collections.abc import AsyncGenerator, Callable
from typing import Any

from whitespace.agents._profile_merge import merge_profiles
from whitespace.config import Config
from whitespace.models.router import ModelRouter
from whitespace.schemas.profile import ProfessionalProfile
from whitespace.timebox import TimeBoxExceeded, within
from whitespace.tools.document_loader import DocumentLoader
from whitespace.tools.loaders._chunking import DEFAULT_CHUNK_CHARS

logger = logging.getLogger(__name__)

_BATCH_SEPARATOR = "\n\n---\n\n"

_SYSTEM_PROMPT = """\
You are a professional-profile extraction specialist. You will receive \
the text of one or more professional documents (CV, resume, \
publication list, project descriptions, lab notebooks). Your task is to \
extract a structured profile from the text.

Extract the following:

1. **hard_skills**: specific technical skills such as programming languages, \
frameworks, lab techniques, instruments, and software tools. Be concrete \
("Python", "flow cytometry") not vague ("programming", "lab skills").

2. **domain_knowledge**: subject-matter domains the person has worked \
in ("computational biology", "semiconductor fabrication", "natural \
language processing"). Capture breadth.

3. **methodologies**: research or engineering methodologies they \
practise ("agile", "CRISPR-Cas9 gene editing", "finite element \
analysis", "randomised controlled trials").

4. **past_projects**: notable projects. For each, extract:
   - name: project or engagement name
   - description: what the project accomplished
   - technologies: tools/frameworks/technologies used
   - outcomes: key results, publications, or deliverables

5. **publication_topics**: topics covered in publications or patents.

6. **years_experience**: approximate years of professional experience, \
if determinable from dates in the text. Return null if unclear.

Return valid JSON matching the schema provided. Do not invent information \
that is not in the source text. If a field has no evidence, return an \
empty list (or null for years_experience).\
"""

_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "ProfessionalProfile",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "hard_skills": {"type": "array", "items": {"type": "string"}},
                "domain_knowledge": {"type": "array", "items": {"type": "string"}},
                "methodologies": {"type": "array", "items": {"type": "string"}},
                "past_projects": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "description": {"type": "string"},
                            "technologies": {"type": "array", "items": {"type": "string"}},
                            "outcomes": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["name", "description", "technologies", "outcomes"],
                        "additionalProperties": False,
                    },
                },
                "publication_topics": {"type": "array", "items": {"type": "string"}},
                "years_experience": {"type": ["integer", "null"]},
            },
            "required": [
                "hard_skills",
                "domain_knowledge",
                "methodologies",
                "past_projects",
                "publication_topics",
                "years_experience",
            ],
            "additionalProperties": False,
        },
    },
}


class ProfileAgent:
    """Streams uploaded profile documents in bounded chunks and merges partial profiles."""

    def __init__(
        self,
        config: Config,
        router: ModelRouter,
        loader: DocumentLoader,
        *,
        max_batch_chars: int = DEFAULT_CHUNK_CHARS,
    ) -> None:
        self._config = config
        self._router = router
        self._loader = loader
        self._max_batch_chars = max_batch_chars

    async def run(self, doc_paths: list[str]) -> ProfessionalProfile:
        logger.info("ProfileAgent: analysing %d documents", len(doc_paths))
        if not doc_paths:
            raise ValueError("ProfileAgent requires at least one document path")

        merged: ProfessionalProfile | None = None
        async with contextlib.aclosing(self._iter_batches(doc_paths)) as batches:
            async for batch in batches:
                partial = await self._extract_batch(batch)
                merged = merge_profiles(merged, partial)

        if merged is None:
            raise ValueError("All uploaded documents were empty")
        return merged

    def _slice_result(
        self, done: bool, next_batch: int, merged: ProfessionalProfile | None
    ) -> dict[str, Any]:
        profile = merged.model_dump(mode="json") if merged is not None else None
        return {"done": done, "next": next_batch, "profile": profile}

    async def extract_slice(
        self,
        doc_paths: list[str],
        *,
        start_batch: int = 0,
        seconds: float | None = None,
        partial: ProfessionalProfile | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> dict[str, Any]:
        """Extract batches from ``start_batch`` while ``seconds`` remain."""
        if not doc_paths or start_batch < 0:
            raise ValueError("ProfileAgent requires non-empty doc_paths and start_batch >= 0")
        end_at = None if seconds is None else clock() + max(0.0, seconds)
        merged, next_batch, idx = partial, start_batch, 0
        async with contextlib.aclosing(self._iter_batches(doc_paths)) as batches:
            async for batch in batches:
                if idx < start_batch:
                    idx += 1
                    continue
                if end_at is not None:
                    left = end_at - clock()
                    if left <= 0.0:
                        return self._slice_result(False, next_batch, merged)
                    try:
                        extracted = await within(self._extract_batch(batch), left)
                    except TimeBoxExceeded:
                        return self._slice_result(False, next_batch, merged)
                else:
                    extracted = await self._extract_batch(batch)
                merged = merge_profiles(merged, extracted)
                next_batch, idx = idx + 1, idx + 1
        if merged is None:
            raise ValueError("All uploaded documents were empty")
        return self._slice_result(True, next_batch, merged)

    async def _iter_batches(self, doc_paths: list[str]) -> AsyncGenerator[str, None]:
        buf: list[str] = []
        size = 0
        sep_len = len(_BATCH_SEPARATOR)
        for path in doc_paths:
            async with contextlib.aclosing(
                self._loader.iter_chunks(path, max_chars=self._max_batch_chars)
            ) as chunks:
                async for chunk in chunks:
                    if not chunk.strip():
                        continue
                    added = len(chunk) + (sep_len if buf else 0)
                    if buf and size + added > self._max_batch_chars:
                        yield _BATCH_SEPARATOR.join(buf)
                        buf.clear()
                        size = 0
                        added = len(chunk)
                    buf.append(chunk)
                    size += added
        if buf:
            yield _BATCH_SEPARATOR.join(buf)

    async def _extract_batch(self, corpus: str) -> ProfessionalProfile:
        result = await self._router.call(
            role="profile_extractor",
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": corpus},
            ],
            temperature=0.0,
            response_format=_RESPONSE_FORMAT,
        )
        parsed = json.loads(result["content"])
        return ProfessionalProfile.model_validate(parsed)
