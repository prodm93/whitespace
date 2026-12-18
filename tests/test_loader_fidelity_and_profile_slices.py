"""Real-library fidelity, PDF memory release, lossless merge, and sliced profile extraction."""

from __future__ import annotations

import csv
import json
import tracemalloc
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import docx
import pytest
from _durable_fakes import FakeDurableContext
from _saas_helpers import FakePipeline, FakeStore, install_runtime

from whitespace.agents._profile_merge import merge_profiles
from whitespace.agents.profile_agent import ProfileAgent
from whitespace.config import Config
from whitespace.schemas.profile import ProfessionalProfile, ProjectSummary
from whitespace.tools.document_loader import DocumentLoader
from whitespace.tools.loaders.csv_loader import CsvLoader
from whitespace.tools.loaders.docx_loader import DocxLoader
from whitespace.tools.loaders.pdf_loader import PdfLoader


def _write_minimal_pdf(path: Path, page_count: int) -> None:
    """Write a valid multi-page PDF with real text streams for pdfplumber."""
    objects: list[bytes] = []
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(page_count))
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {page_count} >>".encode("ascii"))
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i in range(page_count):
        page_obj = 4 + 2 * i
        content_obj = page_obj + 1
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_obj} 0 R >>".encode("ascii")
        )
        lines = "\n".join(
            f"BT /F1 10 Tf 50 {750 - 14 * row} Td (Page {i} line {row} electrolyte data) Tj ET"
            for row in range(15)
        ).encode("ascii")
        objects.append(
            f"<< /Length {len(lines)} >>\nstream\n".encode("ascii") + lines + b"\nendstream"
        )

    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for idx, body in enumerate(objects, start=1):
        offsets.append(len(buf))
        buf.extend(f"{idx} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    trailer = f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
    buf.extend(trailer.encode("ascii"))
    path.write_bytes(bytes(buf))


def test_pdf_loader_releases_textmap_caches_across_pages(tmp_path: Path) -> None:
    pdf_path = tmp_path / "many_pages.pdf"
    _write_minimal_pdf(pdf_path, 25)

    tracemalloc.start()
    try:
        before, _ = tracemalloc.get_traced_memory()
        chunks = list(PdfLoader().iter_chunks(str(pdf_path), max_chars=2000))
        after, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    combined = "\n".join(chunks)
    assert "Page 0 line 0" in combined
    assert "Page 24 line 14" in combined
    assert (after - before) < 3 * 1024 * 1024
    assert peak < 10 * 1024 * 1024


def test_docx_loader_preserves_tabs_line_breaks_and_table_cell_paragraphs(tmp_path: Path) -> None:
    docx_path = tmp_path / "formatted.docx"
    doc = docx.Document()
    p = doc.add_paragraph()
    run = p.add_run("Python")
    run.add_tab()
    run.add_text("Rust")
    run.add_break()
    run.add_text("Java")

    table = doc.add_table(rows=1, cols=2)
    cell0 = table.cell(0, 0)
    cell0.text = "C++"
    cell0.add_paragraph("SQL")
    table.cell(0, 1).text = "CUDA"
    doc.save(str(docx_path))

    extracted = DocxLoader().load(str(docx_path))
    assert "Python\tRust\nJava" in extracted
    assert "C++\nSQL | CUDA" in extracted


def test_csv_loader_reads_fields_over_128kib_without_truncating_later_rows(tmp_path: Path) -> None:
    csv_path = tmp_path / "wide.csv"
    huge_value = "Z" * 150_000
    csv_path.write_text(f"id,body\n1,{huge_value}\n2,surviving-second-row\n", encoding="utf-8")

    prev_limit = csv.field_size_limit()
    try:
        extracted = CsvLoader().load(str(csv_path))
    finally:
        csv.field_size_limit(prev_limit)
    assert huge_value in extracted
    assert "surviving-second-row" in extracted


def test_merge_profiles_retains_distinct_descriptions_for_same_project_name() -> None:
    first = ProfessionalProfile(
        past_projects=[
            ProjectSummary(
                name="Atlas",
                description="Designed ceramic separator coating.",
                technologies=["XRD"],
                outcomes=["Patent A"],
            )
        ]
    )
    second = ProfessionalProfile(
        past_projects=[
            ProjectSummary(
                name="atlas",
                description="Cut dendrite growth by 40% at scale.",
                technologies=["SEM"],
                outcomes=["Paper B"],
            )
        ]
    )

    merged = merge_profiles(first, second)
    assert len(merged.past_projects) == 1
    desc = merged.past_projects[0].description
    assert "Designed ceramic separator coating." in desc
    assert "Cut dendrite growth by 40% at scale." in desc
    assert merge_profiles(merged, second).past_projects[0].description == desc


def test_saas_extract_profile_slices_deterministically_and_closes_loaders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    import _actions
    import _artifacts
    import _dispatch
    import _runtime

    f1 = tmp_path / "doc1.txt"
    f2 = tmp_path / "doc2.txt"
    f1.write_text("A" * 60, encoding="utf-8")
    f2.write_text("B" * 60, encoding="utf-8")

    now = [0.0]
    calls: list[str] = []
    closed_loaders: list[str] = []

    class _TrackingLoader(DocumentLoader):
        async def iter_chunks(self, path: str, max_chars: int = 80_000) -> Any:
            try:
                async for chunk in super().iter_chunks(path, max_chars=max_chars):
                    yield chunk
            finally:
                closed_loaders.append(Path(path).name)

    class _ClockRouter:
        async def call(self, *, messages: list[dict[str, Any]], **_kw: Any) -> dict[str, Any]:
            text = str(messages[-1]["content"])
            calls.append(text)
            now[0] += 220.0
            skill = "SkillA" if "A" in text else "SkillB"
            prof = ProfessionalProfile(hard_skills=[skill], domain_knowledge=["energy"])
            return {"content": prof.model_dump_json()}

    config = Config(_env_file=None, openrouter_api_key="")  # type: ignore[call-arg]
    agent = ProfileAgent(config, _ClockRouter(), _TrackingLoader(), max_batch_chars=60)  # type: ignore[arg-type]

    async def _slice_with_clock(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return await agent.extract_slice(*args, **kwargs, clock=lambda: now[0])

    pipeline = FakePipeline()
    pipeline.extract_profile_slice = _slice_with_clock  # type: ignore[attr-defined]
    install_runtime(monkeypatch, pipeline, FakeStore(), request)
    monkeypatch.setattr(_actions, "localise_paths", AsyncMock(return_value=[str(f1), str(f2)]))
    _runtime.run(_runtime.open_run("u1"))

    ctx = FakeDurableContext()
    session: dict[str, Any] = {"profile_paths": ["uploads/u1/doc1.txt", "uploads/u1/doc2.txt"]}
    res = _dispatch._handle_extract_profile(session, ctx, "job-slice-prof")

    assert ctx.step_calls == ["extract_profile_1", "extract_profile_2"]
    assert calls == ["A" * 60, "B" * 60]
    assert "doc1.txt" in closed_loaders and "doc2.txt" in closed_loaders
    assert "2 hard skills" in res.result
    saved = _runtime.run(_artifacts.load_artifact("job-slice-prof", session["profile_ref"]))
    assert sorted(saved["hard_skills"]) == ["SkillA", "SkillB"]
    for step_val in ctx._journal.values():
        assert len(json.dumps(step_val).encode("utf-8")) < 4096
