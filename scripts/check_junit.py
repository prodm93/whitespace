"""Fail unless a JUnit report shows at least one test and no skip, failure or error."""

from __future__ import annotations

import sys
from pathlib import Path
from xml.etree import ElementTree


def problem(report: Path) -> str | None:
    """What is wrong with the run in ``report``, or ``None`` when every test passed."""
    if not report.is_file():
        return f"{report} is missing"
    try:
        suites = list(ElementTree.parse(report).getroot().iter("testsuite"))
    except ElementTree.ParseError as error:
        return f"{report} cannot be read: {error}"
    totals = {
        name: sum(int(suite.get(name, "0")) for suite in suites)
        for name in ("tests", "skipped", "failures", "errors")
    }
    if totals["tests"] == 0:
        return "no test ran"
    bad = [f"{count} {name}" for name, count in totals.items() if name != "tests" and count]
    return ", ".join(bad) or None


if __name__ == "__main__":
    found = problem(Path(sys.argv[1]))
    if found:
        sys.exit(f"Graph tests: {found}")
