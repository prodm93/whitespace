"""Bounded-memory streaming profile extraction across large and mixed document collections."""

from __future__ import annotations

import json
import re
import tracemalloc
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook

from whitespace.agents._profile_merge import merge_profiles
from whitespace.agents.profile_agent import ProfileAgent
from whitespace.config import Config
from whitespace.schemas.profile import ProfessionalProfile, ProjectSummary
from whitespace.tools.document_loader import DocumentLoader


class _FactCapturingRouter:
    """Records max prompt size, traced live memory at call time, and extracts marker tokens."""

    def __init__(self) -> None:
        self.calls: int = 0
        self.max_prompt_chars: int = 0
        self.max_traced_bytes: int = 0

    async def call(self, *, messages: list[dict[str, str]], **_kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        user_content = messages[-1]["content"]
        self.max_prompt_chars = max(self.max_prompt_chars, len(user_content))
        if tracemalloc.is_tracing():
            current, peak = tracemalloc.get_traced_memory()
            self.max_traced_bytes = max(self.max_traced_bytes, current, peak)
        skills = re.findall(r"SKILL_MARKER_\w+", user_content)
        domains = re.findall(r"DOMAIN_MARKER_\w+", user_content)
        years_matches = [int(y) for y in re.findall(r"YEARS_(\d+)", user_content)]
        payload = {
            "hard_skills": skills,
            "domain_knowledge": domains,
            "methodologies": [],
            "past_projects": [],
            "publication_topics": [],
            "years_experience": max(years_matches) if years_matches else None,
        }
        return {"content": json.dumps(payload)}


async def test_twenty_half_megabyte_txt_files_stay_memory_bounded_without_truncation(
    tmp_path: Path,
) -> None:
    filler = "x" * (512 * 1024 - 64)
    paths: list[str] = []
    for idx in range(20):
        file_path = tmp_path / f"profile_{idx:02d}.txt"
        # Place one unique marker at the start and another at the very end of every file.
        file_path.write_text(
            f"SKILL_MARKER_START_{idx:02d}\n{filler}\n"
            f"SKILL_MARKER_END_{idx:02d}\nYEARS_{idx + 1}\n",
            encoding="utf-8",
        )
        paths.append(str(file_path))

    router = _FactCapturingRouter()
    agent = ProfileAgent(Config(_env_file=None), router, DocumentLoader())  # type: ignore[arg-type,call-arg]

    tracemalloc.start()
    try:
        profile = await agent.run(paths)
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    # Working set must stay tightly bounded (O(chunk)), nowhere near the 20 MiB full-corpus size.
    assert peak_bytes < 4 * 1024 * 1024
    assert router.max_prompt_chars <= 100_000
    assert router.calls > 1
    # Zero truncation: start and end markers from all 20 files must survive in the merged profile.
    expected_skills = {f"SKILL_MARKER_START_{i:02d}" for i in range(20)} | {
        f"SKILL_MARKER_END_{i:02d}" for i in range(20)
    }
    assert expected_skills.issubset(set(profile.hard_skills))
    assert profile.years_experience == 20


async def test_mixed_formats_stream_and_merge_without_loss(tmp_path: Path) -> None:
    txt = tmp_path / "bio.txt"
    txt.write_text("SKILL_MARKER_TXT DOMAIN_MARKER_BIO YEARS_7", encoding="utf-8")

    csv_file = tmp_path / "pubs.csv"
    csv_file.write_text("skill,domain\nSKILL_MARKER_CSV,DOMAIN_MARKER_CSV\n", encoding="utf-8")

    xlsx_file = tmp_path / "projects.xlsx"
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Skill", "Domain"])
    ws.append(["SKILL_MARKER_XLSX", "DOMAIN_MARKER_XLSX"])
    wb.save(xlsx_file)

    from docx import Document

    docx_file = tmp_path / "cv.docx"
    doc = Document()
    doc.add_paragraph("SKILL_MARKER_DOCX_PARA")
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "SKILL_MARKER_DOCX_CELL"
    table.rows[0].cells[1].text = "DOMAIN_MARKER_DOCX"
    doc.save(str(docx_file))

    router = _FactCapturingRouter()
    agent = ProfileAgent(Config(_env_file=None), router, DocumentLoader())  # type: ignore[arg-type,call-arg]

    profile = await agent.run([str(txt), str(csv_file), str(xlsx_file), str(docx_file)])

    # Small mixed collection still fits in one single LLM call.
    assert router.calls == 1
    assert set(profile.hard_skills) == {
        "SKILL_MARKER_TXT",
        "SKILL_MARKER_CSV",
        "SKILL_MARKER_XLSX",
        "SKILL_MARKER_DOCX_PARA",
        "SKILL_MARKER_DOCX_CELL",
    }
    assert set(profile.domain_knowledge) == {
        "DOMAIN_MARKER_BIO",
        "DOMAIN_MARKER_CSV",
        "DOMAIN_MARKER_XLSX",
        "DOMAIN_MARKER_DOCX",
    }
    assert profile.years_experience == 7


async def test_empty_documents_still_raise_value_error(tmp_path: Path) -> None:
    empty = tmp_path / "blank.txt"
    empty.write_text("   \n\t  ", encoding="utf-8")
    agent = ProfileAgent(
        Config(_env_file=None),  # type: ignore[call-arg]
        _FactCapturingRouter(),  # type: ignore[arg-type]
        DocumentLoader(),
    )
    with pytest.raises(ValueError, match="empty"):
        await agent.run([str(empty)])


def test_merge_profiles_deduplicates_skills_and_merges_projects() -> None:
    first = ProfessionalProfile(
        hard_skills=["Python", "CUDA"],
        domain_knowledge=["robotics"],
        methodologies=["TDD"],
        past_projects=[
            ProjectSummary(
                name="Alpha",
                description="Short",
                technologies=["Python"],
                outcomes=["Paper 1"],
            )
        ],
        publication_topics=["planning"],
        years_experience=5,
    )
    second = ProfessionalProfile(
        hard_skills=["python", "Rust"],
        domain_knowledge=["Robotics", "energy"],
        methodologies=["tdd", "FEM"],
        past_projects=[
            ProjectSummary(
                name="alpha",
                description="Longer detailed summary of Alpha",
                technologies=["python", "C++"],
                outcomes=["Paper 1", "Patent 2"],
            ),
            ProjectSummary(name="Beta", description="New", technologies=[], outcomes=[]),
        ],
        publication_topics=["Planning", "batteries"],
        years_experience=9,
    )

    merged = merge_profiles(first, second)

    assert merged.hard_skills == ["Python", "CUDA", "Rust"]
    assert merged.domain_knowledge == ["robotics", "energy"]
    assert merged.methodologies == ["TDD", "FEM"]
    assert merged.publication_topics == ["planning", "batteries"]
    assert merged.years_experience == 9
    assert [p.name for p in merged.past_projects] == ["Alpha", "Beta"]
    assert "Short" in merged.past_projects[0].description
    assert "Longer detailed summary of Alpha" in merged.past_projects[0].description
    assert merged.past_projects[0].technologies == ["Python", "C++"]
    assert merged.past_projects[0].outcomes == ["Paper 1", "Patent 2"]
