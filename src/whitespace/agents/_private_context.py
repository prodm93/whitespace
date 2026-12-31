"""Container and mapping context around a secret label: quotes, markup tags, comments and braces."""

from __future__ import annotations

import re

from whitespace.agents._private_patterns import NAME

_FLAGS = re.IGNORECASE
NAMES_A_SECRET = re.compile(rf"[\"']?(?:name|key|id)[\"']?\s*[:=]\s*[\"']?{NAME}[\"']?,?", _FLAGS)
# An item of a YAML object in braces ends at its comma, and can have spaces.
_NEXT_ITEM = re.compile(r"[{,][\s#>+]*[\"']?$")
_END_OF_ITEM = re.compile(r"[,}\]]")
_AFTER_TAG = re.compile(r"(?<=[\w/\"'])(?:>|&gt;)(?:[ \t]|&nbsp;)*$")
_AFTER_XML_COMMENT = re.compile(r"<!--\s*$")
_NEXT_INLINE_TAG = re.compile(r"<|&lt;")
_SENTENCE_END = re.compile(r"[.;!?]\s+[A-Z]")
_INLINE_VALUE_WORDS = 10
_FLOW_SCAN_CHARS = 500
_FOLLOWING_LABEL = re.compile(rf"{NAME}[ \t]*(?:[:=]|<-)[ \t]*$", _FLAGS)


def inline_tag_end(text: str, start: int, limit: int) -> int | None:
    """Position of the next markup tag before ``limit`` for a short inline value."""
    next_tag = _NEXT_INLINE_TAG.search(text, start, limit)
    if next_tag is not None:
        span = text[start : next_tag.start()].strip()
        if span and len(span.split()) <= _INLINE_VALUE_WORDS and not _SENTENCE_END.search(span):
            return next_tag.start()
    return None


def enclosing_quote_end(text: str, label: re.Match[str], line_end: int, start: int) -> int | None:
    """Closing quote on the same line when a quote opened right before the label name."""
    if label.start() == 0:
        return None
    quote = text[label.start() - 1]
    if quote not in ('"', "'") or quote in label[0]:
        return None
    if label.start() >= 2 and (
        text[label.start() - 2].isalnum() or text[label.start() - 2] == "\\"
    ):
        return None
    place = start
    nested = start < line_end and text[start] == quote
    boundary = None
    if nested:
        if text.startswith(quote * 3, start):
            if text.find(quote * 3, start + 3, line_end) >= 0:
                return None
            place += 3
            boundary = place - 1
        elif text.startswith(quote * 2, start):
            place += 2
        else:
            place += 1
            if place == line_end or text[place] in " \t,;":
                boundary = start

    # A doubled quote can be escaped data or close both the value and setting.
    # Keep scanning to the first single quote, even across assignment-like text.
    while place < line_end:
        if text[place] == "\\":
            place += 2
        elif text[place] != quote:
            place += 1
        elif text.startswith(quote * 2, place):
            boundary = place + 1
            place += 2
        else:
            if boundary is not None and _opens_argument(text, boundary, place, line_end):
                return boundary
            return place + 1 if nested else place
    return boundary


def _opens_argument(text: str, boundary: int, place: int, end: int) -> bool:
    """A quote before another argument starts a new value, regardless of intervening flags."""
    if _FOLLOWING_LABEL.search(text, boundary + 1, place):
        return True
    if place + 1 >= end or text[place + 1] in " \t,;]}":
        return False
    return text[place - 1] in " \t=:,;"


def container_end(text: str, label: re.Match[str], line_end: int, start: int) -> int | None:
    """End of a value bounded by an XML comment, markup tag or brace mapping."""
    before = max(0, label.start() - 40), label.start()
    if _AFTER_XML_COMMENT.search(text, *before):
        closing = text.find("-->", start, min(len(text), start + _FLOW_SCAN_CHARS))
        if closing >= 0:
            return closing
    if (
        _AFTER_TAG.search(text, *before)
        and (tag_end := inline_tag_end(text, start, line_end)) is not None
    ):
        return tag_end
    if _NEXT_ITEM.search(text, *before) and text.rfind("{", 0, label.start()) >= 0:
        found = _END_OF_ITEM.search(text, start)
        return found.start() if found else len(text)
    return None


def in_secret_flow(text: str, label_start: int) -> bool:
    """Whether an enclosing ``{...}`` mapping holds a sibling field that names a secret."""
    left = _enclosing_brace(text, label_start, -1)
    if left < 0:
        return False
    right = _enclosing_brace(text, label_start, 1)
    end = min(len(text), label_start + _FLOW_SCAN_CHARS) if right < 0 else right
    return NAMES_A_SECRET.search(text, left + 1, end) is not None


def _enclosing_brace(text: str, place: int, step: int) -> int:
    """Index of the enclosing ``{`` (``step=-1``) or ``}`` (``step=1``) within a fixed window."""
    target, other = ("{", "}") if step < 0 else ("}", "{")
    depth, index = 0, place + step
    limit = (
        max(-1, place - _FLOW_SCAN_CHARS) if step < 0 else min(len(text), place + _FLOW_SCAN_CHARS)
    )
    while index != limit and 0 <= index < len(text):
        char = text[index]
        if char == other:
            depth += 1
        elif char == target:
            if depth == 0:
                return index
            depth -= 1
        index += step
    return -1
