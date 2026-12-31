"""Punctuation and spacing around citations removed from prose."""

import re
from collections.abc import Callable

# Stands for a removed key until the space around it is closed.
GONE = "\x00"
# Horizontal whitespace, excluding all the line boundaries recognised by str.splitlines().
_SPACE = r"[^\S\r\n\v\f\x1c-\x1e\x85\u2028\u2029]"
_JOIN = rf"{_SPACE}*(?:(?:[,;]|\b(?:and|or)\b){_SPACE}*)*"
_WRAPPED = re.compile(rf"\[{GONE}\]|\({GONE}\)")
_RUN = re.compile(rf"{GONE}(?:{_JOIN}{GONE})+", re.IGNORECASE)
_LAST = re.compile(rf"(\[[^\[\]]+\]){_JOIN}{GONE}{_SPACE}*(?=[.!?])", re.IGNORECASE)


def close_gaps(text: str, cited_keys: Callable[[str], set[str]]) -> str:
    """Remove separators from a citation list without consuming words like Portland, OR."""

    def final(match: re.Match[str]) -> str:
        before = match[1]
        return before if cited_keys(before) else match.group()

    # A wrapper can enclose a single missing key or a list of them.
    rest = _RUN.sub(GONE, _WRAPPED.sub(GONE, text))
    rest = _RUN.sub(GONE, _WRAPPED.sub(GONE, rest))
    rest = _LAST.sub(final, rest)
    rest = re.sub(rf"{GONE}[ \t]*(?:and|or)(?=[ \t]+\[)", GONE, rest)
    rest = re.sub(rf"(?<=\])[ \t]+(?:and|or)[ \t]*{GONE}", "", rest)
    rest = re.sub(rf"(?m)(?<![ \t])[ \t]+(?:and|or)[ \t]*{GONE}(?=[,;.:)]|[ \t]*$)", GONE, rest)
    rest = re.sub(rf"(?:[,;][ \t]*{GONE})+(?=[,;\])])", "", rest)
    rest = re.sub(rf"(?<=[\[(]){GONE}[ \t]*[,;]?[ \t]*", "", rest)
    rest = re.sub(rf"(?<=[.!?])[ \t]*{GONE}\.", "", rest)
    rest = re.sub(rf"(?m)(^[ \t]*(?:[-*] )?){GONE}[ \t]*", r"\1", rest)
    rest = re.sub(rf"(?<![ \t])[ \t]*{GONE}", "", rest)
    return rest.strip(" ,;")
