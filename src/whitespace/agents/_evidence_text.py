"""How the graph evidence of the councils reads, one record at a time.

Every name, fact and excerpt comes from a document or a model, so it is shown as one quoted
line. It cannot start a heading or end the list, and a citation in it loses its square brackets.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from whitespace.agents._citations import as_document_text
from whitespace.agents._graph_evidence import EvidenceRecord, EvidenceSource, SourceStatus

_SHORTEST_EXCERPT = 120
_UNLISTED = "  Further sources not listed: "

_NO_TEXT: dict[SourceStatus, str] = {
    "read": "the text is empty",
    "missing": "the text is missing",
    "unread": "the text could not be read",
    "omitted": "the text is left out for length",
}


def fact_line(key: str, record: EvidenceRecord) -> str:
    """The fact with its direction and dates, without its sources."""
    line = (
        f"- [{key}] {_name(record.origin_name)} -> {_name(record.target_name)} "
        f"(relation {quoted(record.relation)}): {quoted(record.content)}"
    )
    if record.clipped:
        line += " [start of a longer fact]"
    dates = [
        f"{label} {date[:10]}"
        for label, date in (
            ("valid from", record.valid_from),
            ("no longer valid from", record.valid_until),
            ("recorded", record.recorded),
        )
        if date
    ]
    return f"{line} ({'; '.join(dates)})" if dates else line


def unlisted_room(record: EvidenceRecord) -> int:
    """The characters that the number of sources left out takes."""
    total = len(record.source_ids) + record.more_sources
    return len(f"{_UNLISTED}{total}") + 1 if total else 0


def record_lines(
    key: str,
    record: EvidenceRecord,
    sources: Mapping[str, EvidenceSource],
    quoted_at: dict[str, str],
    room: int,
) -> list[str]:
    """The fact and as much of its sources as fits in ``room``; nothing when the fact does not.

    One source is quoted. ``quoted_at`` maps each source already quoted to the key it is
    quoted at, and receives the source quoted here. The sources left out are counted, unless
    there is no room for more than the fact.
    """
    lines = [fact_line(key, record)]
    room -= len(lines[0]) + 1
    if room < 0:
        return []
    has_text = False
    listed = [sources[i] for i in record.source_ids if i in sources]
    left = len(record.source_ids) + record.more_sources
    for source in listed:
        spare = room - (unlisted_room(record) if left > 1 else 0)
        line = None if has_text else _quoted_source(source, quoted_at, spare)
        if line is not None:
            has_text = True
            quoted_at.setdefault(source.source_id, key)
        else:
            line = f"  {_source_label(source)}: {_without_text(source, quoted_at)}"
        if len(line) + 1 > spare:
            break
        lines.append(line)
        room -= len(line) + 1
        left -= 1
    if left and len(f"{_UNLISTED}{left}") + 1 <= room:
        lines.append(f"{_UNLISTED}{left}")
    return lines


def source_line(source: EvidenceSource, key: str, *, room: int) -> str:
    """A source under its own key, with as much of its text as fits in ``room``."""
    start = f"- [{key}] {_source_label(source)}: "
    return start + (_excerpt(source, room - 1 - len(start)) or _without_text(source, {}))


def _quoted_source(source: EvidenceSource, quoted_at: Mapping[str, str], room: int) -> str | None:
    """The source with its text cut to ``room``; ``None`` when it has none to quote here."""
    if source.source_id in quoted_at:
        return None
    start = f"  {_source_label(source)}: "
    text = _excerpt(source, room - 1 - len(start))
    return None if text is None else start + text


def _excerpt(source: EvidenceSource, room: int) -> str | None:
    """The start of the text in quotes, or ``None`` when too little of it fits in ``room``."""
    if not source.excerpt.strip():
        return None
    end = " [start of a longer text]"
    whole = quoted(source.excerpt)
    text = whole
    while len(text) > room - len(end):
        kept = len(json.loads(text)) - (len(text) - (room - len(end)))
        if kept < _SHORTEST_EXCERPT:
            return None
        text = quoted(json.loads(text)[:kept].rstrip())
    return text + (end if source.clipped or text != whole else "")


def _without_text(source: EvidenceSource, quoted_at: Mapping[str, str]) -> str:
    if source.source_id in quoted_at:
        return f"quoted at [{quoted_at[source.source_id]}]"
    return "the text is not shown" if source.excerpt.strip() else _NO_TEXT[source.status]


def _source_label(source: EvidenceSource) -> str:
    label = f"Source {quoted(source.name, limit=400)}" if source.name else "Unnamed source"
    return f"{label}, {source.date[:10]}" if source.date else label


def _name(name: str) -> str:
    return quoted(name) if name.strip() else "(name not available)"


def quoted(text: str, *, limit: int | None = None) -> str:
    """Quote a single line of document text, allowing for JSON escapes in its budget."""
    clean = as_document_text(" ".join(text.split()))
    full = json.dumps(clean, ensure_ascii=False)
    if limit is None or len(full) <= limit:
        return full
    low, high = 0, len(clean)
    while low + 1 < high:
        mid = (low + high) // 2
        if len(json.dumps(clean[:mid] + "...", ensure_ascii=False)) <= limit:
            low = mid
        else:
            high = mid
    return json.dumps(clean[:low] + "...", ensure_ascii=False)
