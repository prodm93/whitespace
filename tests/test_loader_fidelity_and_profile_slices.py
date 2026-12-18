"""Real-library fidelity, PDF memory release, lossless merge, and sliced profile extraction."""

from __future__ import annotations

import csv
import tracemalloc
from pathlib import Path

import docx

from whitespace.agents._profile_merge import merge_profiles
from whitespace.schemas.profile import ProfessionalProfile, ProjectSummary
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
