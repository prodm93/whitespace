"""What one council member saw in the graph, cut to a fixed length and shown to the others."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import Literal

from whitespace.agents._evidence_text import (
    fact_line,
    quoted,
    record_lines,
    source_line,
    unlisted_room,
)
from whitespace.agents._graph_evidence import EvidenceSource, KeyedRecord, SavedModel

ROLE_CHARS = 4_000
_ACTION_CHARS = 1_000
_ASKED_CHARS = 160

ActionStatus = Literal["ok", "empty", "source_missing", "unavailable", "invalid_action"]
Ending = Literal["finished", "cap", "length", "deadline", "failed"]

_STATUS: dict[ActionStatus, str] = {
    "ok": "answered",
    "empty": "no match, which does not show that nothing exists",
    "source_missing": "the source is no longer there",
    "unavailable": "not available, so nothing is known",
    "invalid_action": "refused, because the call was not valid",
}
_ENDING: dict[Ending, str] = {
    "finished": "The member stopped by itself.",
    "cap": "The member used all its calls.",
    "length": "The conversation became too long to go on.",
    "deadline": "Time ran out.",
    "failed": "The exploration broke off on an error.",
}


class KeyedSource(SavedModel):
    """An original source; ``key`` is empty when the member saw only its name."""

    key: str = ""
    source: EvidenceSource


class ActionNote(SavedModel):
    """One tool call: how it ended, and the keys of what it showed."""

    tool: str
    status: ActionStatus
    asked: str = ""
    found: str = ""
    keys: tuple[str, ...] = ()


class RoleEvidence(SavedModel):
    """The records of one member under keys that never change.

    ``cited`` are the keys the member's candidates name. ``omitted`` are cited keys whose
    records were left out for length, so that they are not taken for invented ones.
    """

    code: str
    records: tuple[KeyedRecord, ...] = ()
    sources: tuple[KeyedSource, ...] = ()
    actions: tuple[ActionNote, ...] = ()
    ended: Ending = "finished"
    cited: tuple[str, ...] = ()
    omitted: tuple[str, ...] = ()

    @property
    def keys(self) -> frozenset[str]:
        """Every key that a citation can name."""
        return frozenset([*_in_order(self), *self.omitted])


def trim(
    evidence: RoleEvidence,
    cited: Collection[str],
    limit: int = ROLE_CHARS,
    *,
    elsewhere: Collection[str] = (),
) -> RoleEvidence:
    """The part of ``evidence`` that is kept: cited records first, then one from each call.

    The kept records, their sources and the calls read back within ``limit`` characters.
    A record that is shown ``elsewhere`` is left out here; the calls still name its key.
    """
    lengths = {
        item.key: len(fact_line(item.key, item.record)) + 1 + unlisted_room(item.record)
        for item in evidence.records
    }
    lengths |= {i.key: len(source_line(i.source, i.key, room=240)) + 1 for i in evidence.sources}
    lengths = {key: length for key, length in lengths.items() if key not in elsewhere}
    named = [key for key in _in_order(evidence) if key in cited and key in lengths]
    room = limit - _action_room(limit) - _frame(evidence, len(named))
    kept: set[str] = set()
    for key in dict.fromkeys([*named, *_by_turns(evidence.actions)]):
        if key in lengths and lengths[key] <= room:
            kept.add(key)
            room -= lengths[key]
    records = tuple(item for item in evidence.records if item.key in kept)
    linked = {source_id for item in records for source_id in item.record.source_ids}
    return evidence.model_copy(
        update={
            "records": records,
            "sources": tuple(
                item if item.key in kept else item.model_copy(update={"key": ""})
                for item in evidence.sources
                if item.key in kept or item.source.source_id in linked
            ),
            "actions": tuple(
                note.model_copy(
                    update={"keys": tuple(k for k in note.keys if k in kept or k in elsewhere)}
                )
                for note in evidence.actions
            ),
            "cited": tuple(key for key in named if key in kept),
            "omitted": tuple(key for key in named if key not in kept),
        }
    )


def render_role(evidence: RoleEvidence, limit: int = ROLE_CHARS) -> str:
    """The member's records, the cited ones first, then its calls, within ``limit``."""
    calls = _action_lines(evidence, _action_room(limit))
    head = [f"### Graph records of council member {evidence.code}"]
    tail = [*(["Calls:", *calls] if calls else []), _ENDING[evidence.ended]]
    if evidence.omitted:
        tail.append(f"Cited but left out for length: {_keys(evidence.omitted)}")
    lines = {item.key: fact_line(item.key, item.record) for item in evidence.records}
    room = limit - sum(len(line) + 1 for line in (*head, *tail, *lines.values()))
    room -= sum(unlisted_room(item.record) for item in evidence.records)
    single = [item for item in evidence.sources if item.key]
    quoted_at: dict[str, str] = {}
    body: list[str] = []
    for n, item in enumerate(sorted(single, key=lambda s: s.key not in evidence.cited)):
        line = source_line(item.source, item.key, room=max(0, room // (len(single) - n + 1)))
        room -= len(line) + 1
        quoted_at[item.source.source_id] = item.key
        body.append(line)
    sources = {item.source.source_id: item.source for item in evidence.sources}
    facts = []
    for record in sorted(evidence.records, key=lambda r: r.key not in evidence.cited):
        first = len(lines[record.key]) + 1 + unlisted_room(record.record)
        shown = record_lines(record.key, record.record, sources, quoted_at, first + max(0, room))
        shown = shown or [lines[record.key]]
        room -= sum(len(line) + 1 for line in shown) - first
        facts += shown
    return "\n".join([*head, *facts, *body, *tail])


def _in_order(evidence: RoleEvidence) -> list[str]:
    keys = [record.key for record in evidence.records]
    keys += [source.key for source in evidence.sources if source.key]
    return sorted(keys, key=lambda key: int(key.rsplit(".", 1)[1]))


def _by_turns(actions: Iterable[ActionNote]) -> list[str]:
    """The keys of the calls, one from each call in turn."""
    lists = [note.keys for note in actions if note.status == "ok"]
    longest = max(map(len, lists), default=0)
    return [keys[turn] for turn in range(longest) for keys in lists if turn < len(keys)]


def _action_lines(evidence: RoleEvidence, room: int) -> list[str]:
    """One line for each distinct call, answered calls first; the rest are counted."""
    notes = dict.fromkeys(sorted(evidence.actions, key=lambda note: note.status != "ok"))
    lines: list[str] = []
    for n, note in enumerate(notes):
        asked = f" {quoted(note.asked[:_ASKED_CHARS])}" if note.asked else ""
        keys = f" {_keys(note.keys)}" if note.keys else ""
        line = f"- {note.tool}{asked}: {_STATUS[note.status]}{note.found}{keys}"
        if len(line) + 1 > room - 40:
            lines.append(f"- {len(notes) - n} more calls")
            break
        lines.append(line)
        room -= len(line) + 1
    return lines


def _action_room(limit: int) -> int:
    return min(_ACTION_CHARS, limit // 4)


def _frame(evidence: RoleEvidence, cited: int) -> int:
    """The characters of the heading, the ending and the list of omitted keys."""
    return 160 + (len(evidence.code) + 8) * cited


def _keys(keys: Iterable[str]) -> str:
    return ", ".join(f"[{key}]" for key in keys)
