"""Section boundaries and logical records in mixed prose and tables."""

from __future__ import annotations

import re

from whitespace.agents._private_records import is_note

_HEADING = re.compile(r"(?:>\s*)*(?:#{2,6}\s|#\s+\S+\s+\S)")
_INTRODUCTION = re.compile(
    r"^(?:at|above|after|as|before|below|between|during|for|from|if|in|near|on|over|under|"
    r"when|while|with|within|without)\s",
    re.IGNORECASE,
)
_PREDICATE = re.compile(
    r"(?<!\S)\S+\s+(?:is|are|was|were|can|will|does|has|have|[a-z]{3,}(?:s|ed))\b"
)


def is_heading(line: str) -> bool:
    """A section marker is stronger evidence than a short hash comment."""
    return bool(_HEADING.match(line))


def is_paragraph(cells: list[str]) -> bool:
    """A sentence after a heading can contain a comma followed by a space."""
    if len(cells) == 1:
        return len(cells[0].split()) >= 4
    # A number can also be part of a host name. Look for an introductory
    # clause before the comma and a sentence after it.
    if not cells[-1].rstrip().endswith(".") or not _INTRODUCTION.match(cells[0].strip()):
        return False
    if len(cells[0].split()) < 2 or not all(cell[:1].isspace() for cell in cells[1:]):
        return False
    return any(_PREDICATE.search(cell) for cell in cells[1:])


def following_records(lines: list[str]) -> list[str]:
    """Find each next data row in one pass, including across comments and blank lines."""
    following = [""] * len(lines)
    data = ""
    for i in reversed(range(len(lines))):
        following[i] = data
        line = lines[i].strip()
        if line and not is_note(line):
            data = lines[i]
    return following
