"""Citation keys in what a council member writes: which ones exist, and which are invented."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable

from whitespace.agents._citation_punctuation import GONE as _GONE
from whitespace.agents._citation_punctuation import close_gaps
from whitespace.schemas.gap import CandidateGap

# Only square brackets make a citation: "grade G2.5" and "an I4.0 gateway" are words.
_BRACKETS = re.compile(r"\[([^\[\]]*)\]")
_KEY = re.compile(
    r"(?<![\w.])(?:(?:S|[GI]\d+)\.\d+\b(?!\.\d)"
    r"|F\d+(?=\s*(?:$|[,;:&)]|(?:and|or)\b|[/(\u2013-]?\s*(?:F\d|S\.\d|[GI]\d+\.\d))))"
)
# Words that can lead to a key inside brackets. "[ISO 21940 G2.5]" and "[Ford F150]" have others.
_LEADS = frozenset(
    ("also", "and", "based", "by", "cf", "evidence", "fact", "facts", "finding", "findings")
    + ("from", "in", "key", "keys", "on", "or", "per", "record", "records", "ref", "refs", "see")
    + ("source", "sources", "to", "via", "with")
)
# Any other word can stand before a key of ideation, except in "[Table S.3]" and "[an I4.0 kit]".
# "article" and "part" also have an ordinary meaning, so only "[Part S.3]" is a number.
_NUMBERED = frozenset(
    ("act", "annex", "appendix", "chapter", "clause", "eq", "eqs", "equation", "fig")
    + ("figs", "figure", "figures", "part", "sec", "section", "sections", "tab", "table", "tables")
)
# An entry of a list can start with keys that have no brackets: "S.4, S.5: Seal" or "S.4, Seal".
# A gap key or a finding key before other words needs a colon, because "G2.5 is the balance
# grade" and "F150, Ford" are sources.
_BARE = re.compile(
    r"^\s*(?:(?:(?:S|[GI]\d+)\.[1-9]\d*|F\d+)\s*(?:[,;&]|(?:and|or)\b)\s*)*"
    r"(?:(?:(?:S|[GI]\d+)\.[1-9]\d*|F\d+)(?=\s*(?:$|:))|(?:S|I\d+)\.[1-9]\d*(?=[\s,;]))"
)
_RECORD = re.compile(r"(?<![\w.])(?:S|[GI]\d+)\.\d+\b(?!\.\d)")
_SHOWN = re.compile(r"(?m)^- \[((?:S|[GI]\d+)\.\d+)\] ")
_LED = re.compile(rf"(?i:\b(?:{'|'.join(sorted(_LEADS - {'and', 'or'}))})\b[.:]?\s*)+{_GONE}")
_JOINED = r"((?:\s*(?:[,;:&/\u2013-]|\b(?:and|or)\b))*\s*)"
UNSUPPORTED = "(unsupported: none of the cited records exists)"


def cited_keys(text: str) -> set[str]:
    """Every key of a finding or a record that ``text`` cites in square brackets."""
    groups = _BRACKETS.finditer(text)
    return {key.group() for group in groups for key in _keys(group.group(1))}


def entry_keys(entries: Iterable[str], records: Collection[str] = ()) -> set[str]:
    """Every key that a list of evidence cites: in square brackets, as ``_BARE`` has it at the
    start of an entry, or anywhere when it is one of the ``records``."""
    cited: set[str] = set()
    for entry in entries:
        cited |= cited_keys(_BARE.sub(_in_brackets, entry))
        cited |= set(_RECORD.findall(entry)) & set(records)
    return cited


def shown_keys(view: str) -> set[str]:
    """The keys of the records that a rendered view shows, each at the start of its line."""
    return set(_SHOWN.findall(view))


def as_document_text(text: str) -> str:
    """``text`` with round brackets around the keys that it has in square ones.

    Only the councils cite in square brackets, so a document cannot seem to do so.
    """
    while cited_keys(text):
        text = _BRACKETS.sub(
            lambda group: f"({group.group(1)})" if _keys(group.group(1)) else group.group(), text
        )
    return text


def mark_unsupported(
    gaps: Iterable[CandidateGap], findings_text: str, records: Collection[str]
) -> list[CandidateGap]:
    """The gaps, with a note for the critic on each one that cites only invented keys."""
    existing = cited_keys(findings_text) | set(records)
    marked = []
    for gap in gaps:
        keys = entry_keys(gap.evidence, records)
        if keys and not keys & existing:
            gap = gap.model_copy(update={"evidence": [*gap.evidence, UNSUPPORTED]})
        marked.append(gap)
    return marked


def with_known_keys(text: str, known: Collection[str]) -> str:
    """``text`` without the citation keys that are not in ``known``."""
    return _cleaned(text, lambda keys: keys - set(known))


def without_keys(text: str) -> str:
    """``text`` without any citation key, for a reader who does not have the records."""
    return with_known_keys(text, ())


def without_record_keys(text: str) -> str:
    """``text`` without the keys of graph records, for a reader who does not have them."""
    return _cleaned(text, lambda keys: {key for key in keys if key[0] != "F"})


def known_ideation_sources(entries: Iterable[str], known: Collection[str]) -> list[str]:
    """The provenance of a proposal without the keys that are not in ``known``."""
    return _checked(entries, lambda keys: keys - set(known))


def without_invented(entries: Iterable[str], records: Collection[str]) -> list[str]:
    """The provenance of a need without the graph keys that no record has."""
    return _checked(entries, lambda keys: {key for key in keys if key[0] == "G"} - set(records))


def _checked(entries: Iterable[str], unknown_of: Callable[[set[str]], set[str]]) -> list[str]:
    """The entries without unknown keys.

    An entry that starts with the unknown key of a graph record stands for that record, so it
    is left out unless it has another known key. Any other text is a source and stays.
    """
    kept = []
    for entry in entries:
        # Keys without brackets get them, so that all are read and removed in one way.
        marked = _BARE.sub(_in_brackets, entry)
        keys = cited_keys(marked)
        unknown = unknown_of(keys)
        records = tuple(key for key in unknown if key[0] != "F")
        if keys == unknown and re.sub(r"^\W+", "", marked).startswith(records):
            continue
        if text := _cleaned(marked, unknown_of).strip(" ,;:") if unknown else entry:
            kept.append(text)
    return kept


def _cleaned(text: str, unknown_of: Callable[[set[str]], set[str]]) -> str:
    """``text`` without its unknown keys, also those in brackets around other brackets."""
    while unknown := unknown_of(cited_keys(text)):
        text = _without(text, unknown)
    return text


def _in_brackets(keys: re.Match[str]) -> str:
    return f"[{keys.group().strip()}]"


def _keys(group: str) -> list[re.Match[str]]:
    """The keys in the text between two square brackets."""
    found: list[re.Match[str]] = []
    for match in _KEY.finditer(group):
        before = group[found[-1].end() if found else 0 : match.start()]
        # "Ford (F150)" is a name with its model.
        name = re.search(r"\b([A-Z]\w*)\s*\($", before)
        if match.group()[0] == "F" and name and name.group(1).lower() not in _LEADS:
            continue
        word = re.search(r"\w+$", before.rstrip(" ."))
        if word is None or _leads(word.group(), match.group()):
            found.append(match)
    return found


def _leads(word: str, key: str) -> bool:
    """Whether ``key`` is a citation right after ``word`` inside square brackets."""
    numbered = word.lower() in _NUMBERED and word != "part"
    return word.lower() in _LEADS or (key[0] in "SI" and not key.endswith(".0") and not numbered)


def _without(text: str, unknown: set[str]) -> str:
    """``text`` without its citations of the ``unknown`` keys; its lines stay lines."""

    def cited(group: re.Match[str]) -> str:
        inside = group.group(1)
        gone = [key for key in _keys(inside) if key.group() in unknown]
        if not gone:
            return group.group()
        for key in reversed(gone):
            inside = inside[: key.start()] + _GONE + inside[key.end() :]
        # The words that led to a key go with it, and round brackets that held only such keys.
        run = rf"{_JOINED}(?:{_GONE}{_JOINED})+"
        inside = re.sub(rf"\({run}\)", _GONE, _LED.sub(_GONE, inside))
        inside = re.sub(run, joined, inside)
        return f"[{inside}]" if re.search(r"\w", inside) else _GONE

    def joined(gone: re.Match[str]) -> str:
        """What joins the neighbours of removed keys: a comma, a colon or a word that did
        before, a comma for a dash or a slash, or a space."""
        before, after = gone.string[: gone.start()], gone.string[gone.end() :]
        if not before or not after or before[-1] == "(" or after[0] == ")":
            return ""
        for join in filter(str.strip, gone.groups()):
            if re.search(r"[,;:&]|and|or", join):
                return join
        return ", " if any(map(str.strip, gone.groups())) else " "

    return close_gaps(_BRACKETS.sub(cited, text), cited_keys)
