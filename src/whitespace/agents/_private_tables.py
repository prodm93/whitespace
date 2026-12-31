"""Finds the secrets of a table: the cells below or after the name of a secret."""

from __future__ import annotations

import re

from whitespace.agents._private_patterns import CERTAIN_NAME, NAME, PLAIN_NAME
from whitespace.agents._private_records import (
    BLOCK_SIGN,
    CERTAIN_COLUMN,
    POSSIBLE_COLUMN,
    Columns,
    Record,
    is_note,
    markdown_row,
    record_cells,
)
from whitespace.agents._private_sections import following_records, is_heading, is_paragraph

_FLAGS = re.IGNORECASE
_SIGNS = ("|", "\t", ",", ";")
_ALIGNMENT = re.compile(r":?-+:?")
_ROW_NAME = re.compile(rf"""[\s"'`]*(?:{CERTAIN_NAME}|{NAME})[:\s"'`]*""", _FLAGS)
_LAST_NAME = re.compile(rf"{PLAIN_NAME}[^\w\n]*$", _FLAGS)
_LONG_WORD = re.compile(r"\s*\S{8,}\s*")


def without_cells(text: str, mark: str) -> str:
    """``text`` with ``mark`` in the place of every such cell."""
    lines = text.split("\n")
    _clear_markdown(lines, mark)
    for sign in _SIGNS:
        _clear_records(lines, sign, mark)
    return "\n".join(lines)


def _clear_records(lines: list[str], sign: str, mark: str) -> None:
    table: Columns | None = None
    start: int | None = None
    gap = ""
    section = fenced = False
    following = following_records(lines)
    pipes = sign == "|"
    for number, line in enumerate(lines):
        if not line.strip():
            gap = gap or "\n"
            continue
        cells = record_cells(line, sign)
        stripped = line.strip()
        if stripped.lstrip("> ").startswith(("```", "~~~")):
            fenced = not fenced
        note = is_note(stripped)
        if table is not None and note:
            table.note(stripped)
        heading = bool(gap) and not fenced and is_heading(stripped)
        if section and not note and is_paragraph(cells) and sign not in following[number]:
            table = None
        if len(cells) == 1:
            if note:
                section = heading
                gap = stripped
                continue
            if table is None or table.ends_at(stripped):
                table = None
                gap = ""
                section = False
                continue
        row = Record.parse(cells, pipes, note)
        if table is None:
            if pipes:
                lines[number] = sign.join(_cleared(cells, [], mark, pipes=pipes))
            table = Columns(row)
            start = number
        else:
            if start is not None:
                header = table.header
                lines[start] = sign.join(_cleared(header, header, mark, pipes=pipes))
                start = None
            # Even a plausible new heading may be a record under the old layout.
            clean = _cleared(cells, table.for_values(cells), mark, pipes=pipes)
            data = record_cells(following[number], sign) if row.labels else []
            if table.changes(row, data):
                table = Columns(row, table)
                clean = _cleared(clean, clean, mark, pipes=pipes)
            else:
                table.extend(row, separated=bool(gap))
            lines[number] = sign.join(clean)
        gap = stripped if note else ""
        section = heading and note


def _indented(line: str, body: str) -> str:
    """Keep the row at its original depth inside a possible block scalar."""
    return line[: len(line) - len(line.lstrip())] + body


def _clear_markdown(lines: list[str], mark: str) -> None:
    """Match table columns even when the outer pipes vary from row to row."""
    through = -1
    for i, line in enumerate(lines[:-1]):
        if i <= through:
            continue
        if "|" not in line or "|" not in lines[i + 1]:
            continue
        header = markdown_row(line)
        if not any(POSSIBLE_COLUMN.fullmatch(cell) for cell in header):
            continue
        divider = markdown_row(lines[i + 1])
        if len(divider) != len(header):
            continue
        aligned = all(_ALIGNMENT.fullmatch(cell.strip()) for cell in divider)
        if not aligned and (len(header) != 1 or not line.lstrip().startswith("|")):
            continue
        # Keep the indentation of a possible YAML block and its label intact.
        scalar = BLOCK_SIGN.fullmatch(line) and not line.lstrip().startswith("|")
        for n in range(i + 1, len(lines)):
            row = markdown_row(lines[n])
            if not row:
                break
            through = n
            if len(header) == 1 and CERTAIN_COLUMN.fullmatch(header[0]):
                body = mark
            else:
                body = "|" + "|".join(_cleared(row, header, mark)) + "|"
            lines[n] = _indented(lines[n], body)
        if len(header) == 1 and CERTAIN_COLUMN.fullmatch(header[0]) and not scalar:
            lines[i] = _indented(line, mark)


def _cleared(row: list[str], header: list[str], mark: str, *, pipes: bool = False) -> list[str]:
    """``row`` with ``mark`` for each cell that comes after or below the name of a secret."""
    cleared: list[str] = []
    previous = ""
    chained = False
    first = 1 if row and not row[0].strip() else 0
    for place, original in enumerate(row):
        cell = original
        below = row is not header and place < len(header)
        private_column = below and _gives_away(header[place], cell)
        after_label = previous and cell.strip() and _gives_away(previous, cell)
        if private_column or after_label or (chained and len(cell.strip()) >= 8):
            # A key/value row can follow another one. An inline label can
            # also occur after a quoted setting in the same pipe-separated cell.
            has_next = place + 1 < len(row) and row[place + 1].strip()
            name = _LAST_NAME.search(cell) if pipes and has_next else None
            prefix = cell[: name.start()].strip() if name else ""
            cell = f" {mark} "
            if name and prefix and _ROW_NAME.fullmatch(name[0]):
                # Preserve the role of the next label without restoring any of the value.
                cell += "password" if CERTAIN_COLUMN.fullmatch(name[0]) else "token"
            if private_column:
                row_key = place == first or not CERTAIN_COLUMN.fullmatch(header[place])
                if not row_key or not _ROW_NAME.fullmatch(original):
                    original = ""
        chained = bool(pipes and (private_column or after_label) and _ROW_NAME.fullmatch(original))
        # A column heading must not open a second, line-oriented value.
        if (
            row is header
            and CERTAIN_COLUMN.fullmatch(cell)
            and (
                cell.rstrip().endswith(":")
                or ((not pipes or place == len(row) - 1) and _ROW_NAME.fullmatch(cell))
            )
        ):
            cell = mark
        cleared.append(cell)
        previous = original
    return cleared


def _gives_away(name: str, cell: str) -> bool:
    if name.rstrip().endswith(("{", "[")):
        return False
    if CERTAIN_COLUMN.fullmatch(name):
        return True
    return bool(POSSIBLE_COLUMN.fullmatch(name) and _LONG_WORD.fullmatch(cell))
