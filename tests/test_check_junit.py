"""The report check of the Neo4j job: every test ran and passed, or the job fails."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest


def _script() -> ModuleType:
    path = Path(__file__).resolve().parents[1] / "scripts" / "check_junit.py"
    spec = importlib.util.spec_from_file_location("check_junit", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _report(tmp_path: Path, **counts: int) -> Path:
    values = {"tests": 3, "skipped": 0, "failures": 0, "errors": 0, **counts}
    attributes = " ".join(f'{name}="{count}"' for name, count in values.items())
    path = tmp_path / "results.xml"
    path.write_text(f"<testsuites><testsuite {attributes}/></testsuites>")
    return path


def test_a_run_where_every_test_passed_is_accepted(tmp_path: Path) -> None:
    assert _script().problem(_report(tmp_path)) is None


@pytest.mark.parametrize(
    ("counts", "expected"),
    [
        ({"tests": 0}, "no test ran"),
        ({"skipped": 1}, "1 skipped"),
        ({"failures": 2}, "2 failures"),
        ({"errors": 1}, "1 errors"),
    ],
)
def test_a_skip_a_failure_or_an_empty_run_is_refused(
    tmp_path: Path, counts: dict[str, int], expected: str
) -> None:
    assert _script().problem(_report(tmp_path, **counts)) == expected


def test_a_missing_or_broken_report_is_refused(tmp_path: Path) -> None:
    broken = tmp_path / "broken.xml"
    broken.write_text("<testsuites>")

    assert "missing" in _script().problem(tmp_path / "none.xml")
    assert "cannot be read" in _script().problem(broken)
