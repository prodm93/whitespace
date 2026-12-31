"""Finds the secrets that elements of XML, HTML and property lists hold, whatever is in them."""

from __future__ import annotations

import re

from whitespace.agents._private_context import inline_tag_end
from whitespace.agents._private_patterns import NAME

_FLAGS = re.IGNORECASE | re.DOTALL
# Markup inside another text can have its brackets as entities.
_LESS, _MORE = "(?:<|&lt;)", "(?:>|&gt;)"
_CDATA = rf"{_LESS}!\[CDATA\[.*?(?:\]\]{_MORE}|$)"

OPEN_TAG = re.compile(
    rf"{_LESS}(?P<tag>\w[\w.:-]{{0,60}})"
    rf"(?P<attributes>(?:(?!{_LESS}|{_MORE}).){{0,400}})(?<!\n){_MORE}",
    _FLAGS,
)
_NEXT_TAG = re.compile(rf"{_LESS}[/!]?[\w\[]", _FLAGS)
_SECRET_TAG = re.compile(rf"(?!\w*author)(?:[\w.-]+:)?{NAME}\w{{0,20}}", _FLAGS)
# <entry key="password">
_SECRET_ATTRIBUTE = re.compile(rf"=\s*(?P<quote>[\"']){NAME}(?P=quote)", _FLAGS)
_WITHOUT_CONTENT = {"input", "meta", "param"}
# The rest of <td>Password</td> or <b>Password:</b>, after its first tag
_SECRET_CELL = re.compile(
    rf"\s*{NAME}\s*(?P<inside>:?)\s*{_LESS}/\w[\w.:-]*\s*{_MORE}\s*(?P<outside>[:=]?)\s*", _FLAGS
)
_WORD = re.compile(r"[^\s<]+")


class Elements:
    """The elements of one text. A tag that is never closed is searched for only once."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._never_closed: set[str] = set()

    def end_of_secret(self, tag: re.Match[str]) -> int | None:
        """Where the secret ends that the element of an opening ``tag`` holds or names."""
        attributes = tag["attributes"]
        if attributes.endswith("/") or tag["tag"].casefold() in _WITHOUT_CONTENT:
            return tag.end() if _SECRET_ATTRIBUTE.search(attributes) else None
        if _SECRET_TAG.fullmatch(tag["tag"]) or _SECRET_ATTRIBUTE.search(attributes):
            return self.end_of(tag)
        cell = _SECRET_CELL.match(self._text, tag.end())
        if cell is None:
            return None
        if value := OPEN_TAG.match(self._text, cell.end()):
            return self.end_of(value)
        named = cell["inside"] or cell["outside"]
        return _inline_value_end(self._text, cell.end()) if named else None

    def end_of(self, tag: re.Match[str]) -> int:
        """The end of its closing tag. Without one, an element that starts with another tag was
        cut off and has the rest of the text; else it ends where the next tag starts."""
        name = tag["tag"].casefold()
        if name not in self._never_closed:
            closing = rf"{_CDATA}|(?P<end>{_LESS}/{re.escape(name)}\s*{_MORE})"
            for found in re.compile(closing, _FLAGS).finditer(self._text, tag.end()):
                if found["end"]:
                    return found.end()
            self._never_closed.add(name)
        following = _NEXT_TAG.search(self._text, tag.end())
        if following and self._text[tag.end() : following.start()].strip():
            return following.start()
        return len(self._text)


def _inline_value_end(text: str, start: int) -> int | None:
    """End of a value after a closing label tag, stopping at a closing tag on the same line."""
    line_end = text.find("\n", start)
    limit = len(text) if line_end < 0 else line_end
    if (tag_end := inline_tag_end(text, start, limit)) is not None:
        return tag_end
    word = _WORD.match(text, start)
    return word.end() if word else None
