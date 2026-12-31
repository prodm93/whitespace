"""Remove authentication clauses from SQL statements before line breaks are lost."""

from __future__ import annotations

import heapq
import re
from collections.abc import Iterator

from whitespace.agents._private_patterns import QUOTED

_FLAGS = re.IGNORECASE | re.DOTALL
_SQL_COMMENT = r"(?:/\*(?:[^*]|\*(?!/))*\*/|--[^\n]*)"
_COMMENT = rf"(?:{_SQL_COMMENT}|#[^\n]*)"
_GAP = rf"(?:\s|{_COMMENT})+"
_START = re.compile(
    rf"(?<![\w$#])(?:(?:create|alter){_GAP}(?:or{_GAP}replace{_GAP})?(?:user|role|login)|grant)\b",
    _FLAGS,
)
_PLUGIN = r"""(?:[\w.]+|'[^']*'|"[^"]*"|`[^`]*`)"""
_CLAUSE = (
    rf"\bidentified{_GAP}(?:with{_GAP}{_PLUGIN}{_GAP})?"
    rf"(?:by|as){_GAP}(?:password{_GAP})?(?:{QUOTED})"
    rf"(?:{_GAP}replace{_GAP}(?:{QUOTED}))?"
)


# A single hash starts a MySQL comment, but can belong to an Oracle identifier.
# A comment can start with any number of hashes, including just after TO.
def _tokens(identifier: str) -> re.Pattern[str]:
    return re.compile(
        rf"(?P<end>;)|(?P<comment>{_COMMENT})|(?P<auth>{_CLAUSE})|{QUOTED}"
        rf"|(?P<start>{_START.pattern})(?![\w$#])|(?P<word>{identifier})|(?P<comma>,)",
        _FLAGS,
    )


_IDENTIFIER = r"[\w$]+(?:#+[\w$]+)*"
# A name in a list can end at a comma, host, or authentication clause.
_ACCOUNT_END = rf"(?=(?:\s|{_SQL_COMMENT})*(?:[,@]|\bidentified\b))"
_COMMENTS = _tokens(r"[\w$]+")
_ACCOUNT_LIST = _tokens(rf"{_IDENTIFIER}{_ACCOUNT_END}|[\w$]+")
_AUTH_START = re.compile(r"\bidentified\b", _FLAGS)
_INLINE_AUTH = re.compile(_CLAUSE, _FLAGS)
_NAMES = _tokens(_IDENTIFIER)
_GRANTEES = _tokens(rf"to(?=#)|{_IDENTIFIER}")
_ACCOUNT = r"""(?:[\w.$#%-]+|'(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`)"""
_PRINCIPAL = rf"{_ACCOUNT}(?:\s*@\s*{_ACCOUNT})?"
_RECIPIENTS = re.compile(rf"\s*{_PRINCIPAL}(?:\s*,\s*{_PRINCIPAL})*\s*")


def without_sql_passwords(text: str, mark: str) -> str:
    """Remove credentials for all accounts and authentication factors in each statement."""
    if "identified" not in text.lower():
        return text
    # A hash may be a comment or part of a user name. All readings must
    # see the original statement, including the prefix before its first account.
    readings: tuple[re.Pattern[str], ...] = (_COMMENTS,)
    if "#" in text:
        readings = (_COMMENTS, _ACCOUNT_LIST, _NAMES, _GRANTEES)
    spans = heapq.merge(*(_spans(text, reading) for reading in readings))
    kept: list[str] = []
    done = 0
    for start, end in spans:
        if start >= done:
            kept.extend((text[done:start], mark))
        done = max(done, end)
    return "".join([*kept, text[done:]])


def _inside_name(text: str, comment: re.Match[str]) -> Iterator[int]:
    """A hash within an account can hide a clause that runs past the line break."""
    start = comment.start()
    if not start or text[start - 1].isspace():
        return
    while word := _AUTH_START.search(text, start, comment.end()):
        if clause := _INLINE_AUTH.match(text, word.start()):
            yield clause.end()
            start = clause.end()
        else:
            start = word.end()


def _spans(text: str, tokens: re.Pattern[str]) -> Iterator[tuple[int, int]]:
    place = 0
    while start := _START.search(text, place):
        statement = start.start()
        account = start[0].lower() != "grant"
        resource = multiple = False
        previous = ""
        recipient = None
        names: list[str] = []
        cursor = start.end()
        reading = tokens
        while part := reading.search(text, cursor):
            cursor = part.end()
            if part["end"]:
                place = part.end()
                break
            if part["comment"]:
                if recipient is not None:
                    names.append(text[recipient : part.start()])
                    recipient = part.end()
                if reading is _COMMENTS and part[0].startswith("#"):
                    for end in _inside_name(text, part):
                        if not account:
                            if recipient is None or not _RECIPIENTS.fullmatch(" ".join(names)):
                                break
                            account = True
                            recipient = None
                        yield statement, end
                        statement = end
                        cursor = max(cursor, end)
                continue
            if part["start"]:
                statement = part.start()
                reading = tokens
                account = part[0].lower() != "grant"
                resource = multiple = False
                previous = ""
                recipient = None
            elif part["comma"]:
                multiple = True
            elif part["word"]:
                word = part[0].lower()
                if word == "on":
                    resource = True
                elif word == "to" and recipient is None and not account:
                    prose = previous in {"access", "permission", "permissions", "right", "rights"}
                    if resource or multiple or not prose:
                        names.clear()
                        recipient = part.end()
                        account = resource
                        # After the grant keyword, TO#... can be a user name.
                        if tokens is _GRANTEES:
                            reading = _NAMES
                previous = word
            elif part["auth"]:
                if not account and recipient is not None:
                    names.append(text[recipient : part.start()])
                    account = _RECIPIENTS.fullmatch(" ".join(names)) is not None
                    recipient = None
                if account:
                    yield statement, part.end()
                    statement = part.end()
        else:
            place = len(text)
