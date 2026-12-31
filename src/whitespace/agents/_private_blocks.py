"""Finds secrets that take several lines or levels, as configuration files and markup write them.

They are looked for in the text as it was written: once it is one line, nothing shows where such
a value ends.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable

from whitespace.agents._private_context import container_end, enclosing_quote_end
from whitespace.agents._private_lines import NameLine
from whitespace.agents._private_markup import OPEN_TAG, Elements
from whitespace.agents._private_patterns import CERTAIN_NAME, LABEL, NAME, QUOTED
from whitespace.agents._private_sql import without_sql_passwords
from whitespace.agents._private_tables import without_cells

_FLAGS = re.IGNORECASE
_CSV_FIELD = re.compile(
    r'(?:^|(?<=[,;\t|])) *"(?P<body>(?:[^"]|"")*)"(?= *(?:[,;\t|]|$))', re.MULTILINE
)
_LABEL = re.compile(
    rf"(?P<name>{NAME}|{CERTAIN_NAME}|(?<![\w.-])(?P<field>value))"
    # A type before the value: password: str = "...", password: &'static str = "...",
    # Dim password As String = "..."
    r"""(?:[ \t]*:[ \t]*[&'*]?(?:'\w+[ \t]+)?[\w.<>\[\]|?]{1,30}"""
    r"""(?:,[ \t]*[\w.<>\[\]|?]{1,20})?[ \t]*="""
    r"""|[ \t]+as[ \t]+[\w.<>\[\]()?]{1,40}[ \t]*="""
    r"""|(?:\\?["'`”’]\]?|[*_]{1,3})?[ \t]*"""
    r"""(?::=|[=-]>|<-|[:=：→]|\|(?=[ \t]*(?:#.*)?(?:\n|$)))[*_]{0,3}"""
    r"""|["'][ \t]*(?=\{)|[ \t]+(?:is|was)[ \t]*:"""
    # A line of its own above a block of code
    r"""|(?P<heading>[*_]{0,3}[ \t]*(?=\n\s*?(?:```|~~~|`|[ ]{4}|\t))))[ \t]*""",
    _FLAGS,
)
_FENCES = ('"""', "'''", "```", "~~~")
_PREFIX = re.compile(r"(?:[bfru]{1,2}|[@$]{1,2})(?=[\"'])", _FLAGS)
# One quoted value, or several closed single-line quoted values joined by a sign or line break
_LINE_QUOTED = "|".join((r'"(?:\\[^\n]|""|[^"\\\n])*"', r"'(?:\\[^\n]|''|[^'\\\n])*'"))
_STRINGS = re.compile(
    rf"(?:{QUOTED})(?:[ \t]*[+\\]?[ \t]*\n[ \t]*(?![\"']{LABEL})(?:{_LINE_QUOTED})(?!\s*:))*",
    _FLAGS | re.DOTALL,
)
_IS_NAME = re.compile(r"\s*:")
_ESCAPED_QUOTED = re.compile(r'\\"(?:\\{3}"|(?!\\").)*\\"', re.DOTALL)
_HEREDOC = re.compile(r"<<-?\s*[\"']?(\w+)")
_CLOSES = {"[": "]", "{": "}"}
_NEXT_TAG_OR_LINE = re.compile(r"[<\n]|&lt;")
_NOT_SPACE = re.compile(r"\S")
_LINE_BREAK_TAGS = re.compile(r"(?:(?:<|&lt;)br\s*/?(?:>|&gt;)\s*)+", _FLAGS)


def without_blocks(text: str, mark: str, mask_line: Callable[[str], str]) -> str:
    """``text`` with ``mark`` in the place of every such secret and its name."""
    text = "\n".join(text.splitlines())
    text = _CSV_FIELD.sub(lambda field: _field_text(field, mark, mask_line), text)
    return _without_fields(text, mark)


def _without_fields(text: str, mark: str) -> str:
    text = without_sql_passwords(text, mark)
    text = _replaced(text, OPEN_TAG, Elements(text).end_of_secret, mark)
    text = without_cells(text, mark)
    return _replaced(
        text,
        _LABEL,
        functools.partial(_end_of_value, text, Elements(text)),
        mark,
        strip_quote=True,
    )


def _field_text(field: re.Match[str], mark: str, mask_line: Callable[[str], str]) -> str:
    """A quoted field has one boundary even across line breaks and doubled quotes."""
    body = field["body"]
    clean = body.lstrip()
    label = _LABEL.match(clean)
    if label and not label["field"] and clean[label.end() :].strip():
        body = mark
    elif '""' in body or "\n" in body:
        # Decode once. A field may itself be a command or a complete statement.
        decoded = _without_fields(body.replace('""', '"'), mark)
        body = mask_line(decoded).replace('"', '""')
    else:
        return field[0]
    prefix = field[0][: field[0].index('"')]
    return f'{prefix}"{body}"'


def _replaced(
    text: str,
    start: re.Pattern[str],
    end_of: Callable[[re.Match[str]], int | None],
    mark: str,
    *,
    strip_quote: bool = False,
) -> str:
    kept, done, place = [], 0, 0
    while found := start.search(text, place):
        end = end_of(found)
        if end is None:
            place = found.end()
        else:
            head = found.start()
            if (
                strip_quote
                and head > done
                and text[head - 1] in ('"', "'")
                and text[head - 1] in found[0]
            ):
                head -= 1
            kept += [text[done:head], f" {mark} "]
            done = place = max(end, found.end())
    return "".join([*kept, text[done:]])


def _end_of_value(text: str, elements: Elements, label: re.Match[str]) -> int | None:
    """Where the value of a name ends, when its lines or signs show it; else the rules for one
    line find it."""
    line = NameLine(text, label)
    if label["heading"] is not None and not (line.starts and line.is_certain):
        return None
    is_field = bool(label["field"])
    if is_field and not line.is_beside_a_secret():
        return None
    start = _place_of(_NOT_SPACE, text, label.end())
    if (quoted := enclosing_quote_end(text, label, line.end, start)) is not None:
        return quoted
    if (end := _delimited_end(text, elements, label, line, start)) is not None:
        return end
    if (end := container_end(text, label, line.end, start)) is not None:
        return end
    return line.end_of_block() or line.end_of_short_value(certain=is_field)


def _delimited_end(
    text: str, elements: Elements, label: re.Match[str], line: NameLine, start: int
) -> int | None:
    """End of a value delimited by tags, fences, brackets, quotes or a shell heredoc."""
    if breaks := _LINE_BREAK_TAGS.match(text, start):
        return _place_of(_NEXT_TAG_OR_LINE, text, breaks.end())
    if prefix := _PREFIX.match(text, start):
        start = prefix.end()
    if text[start : start + 3] in _FENCES:
        closing = text.find(text[start : start + 3], start + 3)
        return len(text) if closing < 0 else closing + 3
    if text[start : start + 1] in _CLOSES:
        return _end_of_brackets(text, start)
    if tag := OPEN_TAG.match(text, start):
        return elements.end_of(tag)
    strings = _STRINGS.match(text, start)
    if strings and not _IS_NAME.match(text, strings.end()):
        return strings.end()
    if opened := _HEREDOC.search(text, label.end(), min(line.end, label.end() + 100)):
        closing_line = re.compile(rf"^\s*{opened[1]}\b", re.MULTILINE).search(text, line.end)
        return closing_line.end() if closing_line else len(text)
    return None


def _place_of(sign: re.Pattern[str], text: str, start: int) -> int:
    """Where ``sign`` is next, or the end of the text."""
    found = sign.search(text, start)
    return found.start() if found else len(text)


def _end_of_brackets(text: str, start: int) -> int:
    """The end of a list or an object with all its levels; a text that was cut has no end."""
    open_ones: list[str] = []
    place = start
    while place < len(text):
        char = text[place]
        if char == "\\":
            quoted = _ESCAPED_QUOTED.match(text, place)
            place = quoted.end() - 1 if quoted else place + 1
        elif char in _CLOSES:
            open_ones.append(_CLOSES[char])
        elif char == open_ones[-1]:
            open_ones.pop()
            if not open_ones:
                return place + 1
        elif char == '"' or (char == "'" and not text[place - 1].isalnum()):
            closing = re.compile(rf"(?:\\.|[^\\{char}])*{char}", re.DOTALL).match(text, place + 1)
            place = closing.end() - 1 if closing else place
        place += 1
    return len(text)
