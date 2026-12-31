"""Which lines after the name of a secret belong to its value, by their indentation."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator

from whitespace.agents._private_context import NAMES_A_SECRET, in_secret_flow
from whitespace.agents._private_patterns import CERTAIN_NAME, MIXED, NAME

_FLAGS = re.IGNORECASE
_CERTAIN = re.compile(CERTAIN_NAME, _FLAGS)
# What can stand before a name that starts its line: a quoting or comment sign, bullets, a command
_QUOTING = re.compile(r"[ \t]*(?:[>#+;]+|//|--|<!--)[ \t]?")
_BLOCK_QUOTING = ("#", ">", "+", "//")
_BULLETS = re.compile(r"[ \t]*(?:(?:[-*•]|\d{1,2}[.)])[ \t]+)*")
_BEFORE_NAME = re.compile(r"(?:(?:export|set|env)[ \t]+|\$env:)?[\"'`*_]{0,3}", _FLAGS)
_BULLET = re.compile(r"[-*•]\s")
_LIST_ITEM = re.compile(r"(?:[-*•]|\d{1,2}[.)])\s")
# A value that starts on the next line: after YAML indicators (`|`, `>-`, `!vault |`), pure signs
# such as `*` or `**`, or nothing. A value has at most one tag and one anchor.
_NOTHING_YET = re.compile(
    r"(?:[&!]\S{1,60}(?:\s+|$)){0,2}(?:[|>][-+\d]*|[^\w\s\"'`\[{()]+)?\s*(?:#.*)?"
)
_VALUE_FIELD = re.compile(r"[\"']?value[\"']?\s*[:=]", _FLAGS)
_NEXT_SETTING = re.compile(r"[\"']?[\w.-]+[\"']?\s*[:=](?:\s|$)")
_SECRET_HEAD = re.compile(
    rf"(?:{NAME}|{CERTAIN_NAME})(?:[\"'`”’*_]{{0,3}})[ \t]*(?::=|[=-]>|<-|[:=：|→])[ \t]*$",
    _FLAGS,
)
_DIVIDER = re.compile(r"[|\s:]*[-=]{2,}[|\s:=-]*")
_MIXED_WORD = re.compile(rf"(?<!\S){MIXED}\S{{3}}", _FLAGS)
_LONG_WORD = re.compile(r"\S{8}")
_SENTENCE_END = re.compile(r"[.;!?]\s+[A-Z]")
# After a colon, a line with more words is a sentence and no pass phrase.
_VALUE_WORDS = 10
_MAX_NEIGHBOUR_LINES = 64


class NameLine:
    """The line of a ``label``, which ends with the sign between a name and its value."""

    def __init__(self, text: str, label: re.Match[str]) -> None:
        self._text = text
        self._label_start = label.start()
        self._start = text.rfind("\n", 0, label.start()) + 1
        self.end = _end_of_line(text, label.end())
        before = text[self._start : label.start()]
        quoting = _QUOTING.match(before)
        self._quoting = quoting[0].strip() if quoting else ""
        if self._quoting == "<!--":
            closing = text.find("-->", label.end(), self.end)
            if closing >= 0:
                self.end = closing
        before = before[quoting.end() :] if quoting else before
        bullets = _bullets(before)
        self.starts = _BEFORE_NAME.fullmatch(before, len(bullets)) is not None
        self._column = _width(bullets) if self.starts else _indentation(before)
        self.is_certain = _CERTAIN.fullmatch(label["name"]) is not None
        self._is_setting = "=" in label[0][len(label["name"]) :]
        self._rest = text[label.end() : self.end].strip()
        self.opens = _NOTHING_YET.fullmatch(self._rest) is not None

    def end_of_block(self) -> int | None:
        """The end of the last line below that is part of the value, if there is one."""
        if not (self.starts or self.opens):
            return None
        end, continues = None, self._rest.endswith("\\")
        for stop, line in self._lines_below():
            content = line.strip()
            if not content:
                continue
            width = _indentation(line)
            item_body = content[len(_bullets(content)) :].strip()
            is_new_label = _is_open_secret(item_body)
            in_list = (
                self.opens
                and width == self._column
                and _LIST_ITEM.match(content) is not None
                and not is_new_label
            )
            if (end is not None and is_new_label) or not (
                width > self._column or continues or in_list
            ):
                break
            end, continues = stop, content.endswith("\\")
        return end

    def end_of_short_value(self, *, certain: bool = False) -> int | None:
        """The end of a line that has only a value, also one with spaces. A text of one line
        does not show this."""
        if not (self.starts or self.opens) or "\n" not in self._text:
            return None
        end, value = self.end, self._rest
        if self.opens:
            below = (
                (stop, line.strip())
                for stop, line in self._lines_below()
                if line.strip() and not _DIVIDER.fullmatch(line.strip())
            )
            end, value = next(below, (0, ""))
            if _NEXT_SETTING.match(value):
                return self.end
        words = len(value.split())
        if (words > _VALUE_WORDS and not (self._is_setting or certain)) or (
            not certain and _SENTENCE_END.search(value)
        ):
            return None
        likely = (
            certain
            or self.is_certain
            or words == 1
            or _LONG_WORD.match(value)
            or _MIXED_WORD.search(value)
        )
        return end if value and likely else None

    def is_beside_a_secret(self) -> bool:
        """Whether a field of the same item, such as ``name: DB_PASSWORD``, names a secret."""
        if in_secret_flow(self._text, self._label_start):
            return True
        own = self._text[self._start : self.end]
        if self._quoting and (quoting := _QUOTING.match(own)):
            own = own[quoting.end() :]
        fields = (
            [] if _BULLET.match(own.lstrip()) else list(self._fields(self._lines_above(), up=True))
        )
        fields += self._fields((line for _, line in self._lines_below()), up=False)
        return any(NAMES_A_SECRET.fullmatch(field) for field in fields)

    def _fields(self, lines: Iterable[str], *, up: bool) -> Iterator[str]:
        """The other fields of the item, up to the next value: that one is of another item."""
        for seen, line in enumerate(filter(str.strip, lines), 1):
            if seen > _MAX_NEIGHBOUR_LINES:
                return
            starts_item = _BULLET.match(line.lstrip()) is not None
            field = line[len(_bullets(line)) :].strip()
            width = _width(_bullets(line))
            if width < self._column or (starts_item and not up):
                return
            if width == self._column:
                if _VALUE_FIELD.match(field):
                    return
                yield field
                if starts_item:
                    return

    def _lines_above(self) -> Iterator[str]:
        start = self._start
        while start > 0:
            end = start - 1
            start = self._text.rfind("\n", 0, end) + 1
            line = self._text[start:end]
            quoting = _QUOTING.match(line) if self._quoting else None
            yield line[quoting.end() :] if quoting else line

    def _lines_below(self) -> Iterator[tuple[int, str]]:
        """The end and the text of each line after this one, without the quoting sign."""
        end = self.end
        while end < len(self._text):
            start, end = end + 1, _end_of_line(self._text, end + 1)
            line = self._text[start:end]
            if self._quoting.startswith(_BLOCK_QUOTING):
                quoting = _QUOTING.match(line)
                if quoting is None:
                    return
                line = line[quoting.end() :]
            yield end, line


def _end_of_line(text: str, place: int) -> int:
    end = text.find("\n", place)
    return len(text) if end < 0 else end


def _width(space: str) -> int:
    return len(space.expandtabs())


def _indentation(line: str) -> int:
    return _width(line[: len(line) - len(line.lstrip())])


def _bullets(line: str) -> str:
    """The space and the bullets before the first word of ``line``."""
    found = _BULLETS.match(line)
    return found[0] if found else ""


def _is_open_secret(text: str) -> bool:
    """Whether ``text`` is a standalone secret label whose value starts on the following line."""
    head, sep, rest = text.partition(":")
    if sep and _SECRET_HEAD.fullmatch(f"{head}:") and _NOTHING_YET.fullmatch(rest.strip()):
        return True
    return _SECRET_HEAD.fullmatch(text) is not None
