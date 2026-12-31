"""Track credential columns across short records and adjacent tables."""

from __future__ import annotations

import re
from dataclasses import dataclass

from whitespace.agents._private_layout import (
    COMMON_COLUMNS,
    TYPED_FIELDS,
    field_name,
    public_positions,
)
from whitespace.agents._private_patterns import CERTAIN_NAME, NAME, UNQUALIFIED_NAME

_COMPOUND_VALUE = re.compile(rf"(?!{UNQUALIFIED_NAME}[!?]+$)[^\W_]+[!?]+", re.IGNORECASE)
POSSIBLE_COLUMN = re.compile(rf"[^\w\n]*{NAME}[^\w\n]*", re.IGNORECASE)
CERTAIN_COLUMN = re.compile(rf"[^\w\n]*{CERTAIN_NAME}[^\w\n]*", re.IGNORECASE)
_BOUNDARY = re.compile(
    r"(?:>\s*)*(?:```|~~~|</?(?:pre|code|table)\b|(?:[-*_=.] *){3,}$)", re.IGNORECASE
)
_NOTE = re.compile(r"(?:>\s*)*(?:#{1,6}\s|//|<!--|--\s)")
_METHOD = re.compile(
    r"(?:auth(?:entication)?|login|sign[ _-]?in|method|mechanism|"
    r"mode|scheme|type|protocol|kind|factor)$"
)
_SCHEMA = r"(?:columns?|fields?|headers?|layouts?|schemas?|tables?)"
_CHANGE = r"(?:new|updated|changed|revised|adjusted|reordered|replaced|different)"
_UPDATE = rf"(?:{_CHANGE}\s+{_SCHEMA}|{_SCHEMA}[,\s:]+{_CHANGE})"
_ANNOUNCEMENT = re.compile(rf"{_NOTE.pattern}\s*{_UPDATE}\s*[:.!]?\s*(?:-->)?", re.IGNORECASE)
_INLINE_CHANGE = re.compile(rf"{_NOTE.pattern}\s*{_UPDATE}\s*:", re.IGNORECASE)
_PREFIX = re.compile(rf"{_NOTE.pattern}\s*(?:(?:{_UPDATE}|{_SCHEMA})\s*:\s*)?", re.IGNORECASE)
_CONTINUITY = re.compile(
    rf"\b(?:(?:same|existing|unchanged|original|previous)\s+{_SCHEMA}|"
    rf"{_SCHEMA}\s+(?:are\s+)?(?:unchanged|the same)|no (?:change to|new) {_SCHEMA})\b",
    re.IGNORECASE,
)


_ESCAPED = re.compile(r"\\.")
_IN_QUOTES = re.compile(r'"[^"]*"')
# "password: |-" starts a YAML value on the next lines and is no table row.
BLOCK_SIGN = re.compile(
    rf"(?:[^\w\n|]*\|)?[^\w\n|]*(?:(?:export|set|env)[ \t]+|\d{{1,2}}[.)][ \t]+)?"
    rf"[\"'`*_]{{0,3}}(?:{NAME}|value)[\"'`*_]{{0,3}}[ \t]*[:=][ \t]*"
    r"(?:[&!]\S{1,60}[ \t]+){0,2}\|[-+\d]*[ \t]*(?:#.*)?",
    re.IGNORECASE,
)


def record_cells(line: str, sign: str, *, markdown: bool = False) -> list[str]:
    if sign not in line or (not markdown and sign == "|" and BLOCK_SIGN.fullmatch(line)):
        return [line]
    masked = _IN_QUOTES.sub(lambda quoted: "x" * len(quoted[0]), line)
    if sign == "|":
        masked = _ESCAPED.sub("xx", masked)
    signs = [place for place, char in enumerate(masked) if char == sign]
    starts = [0, *(place + 1 for place in signs)]
    return [line[start:end] for start, end in zip(starts, [*signs, len(line)], strict=True)]


def markdown_row(line: str) -> list[str]:
    """Optional edge pipes are decoration. An escaped pipe belongs to the cell."""
    if "|" not in line:
        return []
    row = record_cells(line, "|", markdown=True)
    if len(row) < 2:
        return []
    return row[int(not row[0].strip()) : len(row) - int(not row[-1].strip())]


@dataclass(frozen=True)
class Record:
    cells: list[str]
    labels: set[int]
    pipes: bool
    commented: bool

    @classmethod
    def parse(cls, cells: list[str], pipes: bool, note: bool) -> Record:
        """A comment can introduce the next header or contain the header itself."""
        fields = cells.copy() if note else cells
        if note:
            fields[0] = _PREFIX.sub("", fields[0].lstrip(), count=1)
            fields[-1] = fields[-1].rstrip().removesuffix("-->")
        labels = {
            i
            for i, cell in enumerate(fields)
            if POSSIBLE_COLUMN.fullmatch(cell) or CERTAIN_COLUMN.fullmatch(cell)
        }
        return cls(fields if labels else cells, labels, pipes, note)


class Columns:
    """The header owns its columns until another header or a section boundary."""

    def __init__(self, row: Record, previous: Columns | None = None) -> None:
        # Extra labels can widen protection without replacing the confirmed layout.
        self._layout = row.cells
        self.header = row.cells.copy()
        self.private = set(row.labels)
        self._methods = {i for i, cell in enumerate(row.cells) if _METHOD.search(field_name(cell))}
        self._prior: dict[int, str] = {}
        if previous:
            self._prior = previous._prior.copy()
            for i in previous.private:
                label = previous.header[i]
                if i not in self._prior or CERTAIN_COLUMN.fullmatch(label):
                    self._prior[i] = label
        self._continuing = False
        self._fields = {field_name(cell) for cell in row.cells if cell.strip()}
        self._seen: set[str] = previous._seen if previous else set(COMMON_COLUMNS)
        self._seen.update(self._fields)
        self._validation_width: int = 0
        if previous and previous.private:
            self._methods.update(previous._methods)
            self._validation_width = max(previous._validation_width, len(previous.header))
            if previous._methods & row.labels:
                # An authentication method can look like a password heading.
                self._validation_width = max(self._validation_width, len(row.cells))
        populated = sum(bool(cell.strip()) for cell in row.cells)
        self._short = not row.pipes and bool(row.labels) and populated > 1

    def ends_at(self, line: str) -> bool:
        """A line without a separator may still be a truncated record."""
        return not self._short or bool(_BOUNDARY.match(line))

    def note(self, line: str) -> None:
        """An explicit continuation applies across comments until a declared change."""
        if self.private and _CONTINUITY.search(line):
            self._continuing = True
        elif _ANNOUNCEMENT.fullmatch(line) or _INLINE_CHANGE.match(line):
            self._continuing = False

    def changes(self, row: Record, following: list[str]) -> bool:
        if not row.labels or self._continuing:
            return False
        if not self.private:
            return True
        names = [field_name(cell) for cell in row.cells]
        if len(following) != len(names) or len(set(names)) != len(names):
            return False
        for i, name in enumerate(names):
            if i in row.labels or name in self._fields or name in COMMON_COLUMNS:
                continue
            if len(name) != 1 or not name.isalpha():
                return False
        if TYPED_FIELDS.intersection(names):
            return True
        return not (self._methods & row.labels or row.commented)

    def for_values(self, cells: list[str]) -> list[str]:
        """A typed public field only releases its own matching values on each row."""
        if not self._prior:
            return self.header
        public = public_positions(self._layout, cells, self._validation_width)
        protected = self.header.copy()
        for i, label in self._prior.items():
            if i >= len(cells) or (i not in self.private and i in public):
                continue
            if i in self.private and not CERTAIN_COLUMN.fullmatch(label):
                continue
            if i >= len(protected):
                protected.extend([""] * (i + 1 - len(protected)))
            protected[i] = label
        return protected

    def extend(self, row: Record, *, separated: bool) -> None:
        """A possible heading can add protection even when the full layout is uncertain."""
        if not self.private or not row.labels:
            return
        corroborated = (
            separated
            or row.commented
            or len(row.labels) > 1
            or not self._seen.isdisjoint(map(field_name, row.cells))
        )
        for i in row.labels:
            # An unformatted word like "MyPassword!" can be a rejected value.
            # Keep the old protection for that cell without changing later rows.
            if (
                i in self._prior
                and i < len(self._layout)
                and field_name(self._layout[i]) in TYPED_FIELDS
                and not corroborated
                and _COMPOUND_VALUE.fullmatch(field_name(row.cells[i]))
            ):
                continue
            if i in self.private and not CERTAIN_COLUMN.fullmatch(row.cells[i]):
                continue
            if i >= len(self.header):
                self.header.extend([""] * (i + 1 - len(self.header)))
            self._seen.add(field_name(row.cells[i]))
            self.header[i] = row.cells[i]
            self.private.add(i)


def is_note(line: str) -> bool:
    """A Markdown heading or a comment preceding more records."""
    return bool(_NOTE.match(line))
