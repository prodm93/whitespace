"""What one council member has seen: the handles it may use and the keys it may cite."""

from __future__ import annotations

import secrets
from collections.abc import Iterable, Mapping
from typing import Literal

from whitespace.agents._council_reads import Facts
from whitespace.agents._evidence_build import fuller, joined
from whitespace.agents._evidence_text import fact_line, quoted, source_line
from whitespace.agents._graph_action_inputs import InvalidAction
from whitespace.agents._graph_evidence import EvidenceRecord, EvidenceSource, KeyedRecord
from whitespace.agents._role_evidence import (
    ActionNote,
    ActionStatus,
    Ending,
    KeyedSource,
    RoleEvidence,
)
from whitespace.domain import Node

RESULT_CHARS = 6_000
_SUMMARY_CHARS = 240

Kind = Literal["entity", "source", "community"]


class RoleLedger:
    """Belongs to one member in one council run. Handles never leave this object as IDs.

    ``known`` maps the IDs of the facts that every member was given to their keys; such a fact
    keeps its key when this member finds it again.
    """

    def __init__(self, code: str, known: Mapping[str, str] | None = None) -> None:
        self.code = code
        self._token = secrets.token_hex(3)
        self._handles: dict[str, tuple[Kind, str]] = {}
        self._visible: frozenset[str] | None = None
        self._issued: dict[tuple[Kind, str], str] = {}
        self._keys = {("fact", record_id): key for record_id, key in (known or {}).items()}
        self._given = len(self._keys)
        self._records: dict[str, KeyedRecord] = {}
        self._sources: dict[str, KeyedSource] = {}
        self._actions: list[ActionNote] = []

    def begin_turn(self) -> None:
        """Every call in the same response can use only the preceding results."""
        self._visible = frozenset(self._handles)

    def _discard_unshown(self, count: int) -> None:
        """A record that did not fit cannot grant a handle."""
        while len(self._handles) > count:
            _, item = self._handles.popitem()
            del self._issued[item]

    def handle(self, kind: Kind, item: str) -> str:
        if (kind, item) not in self._issued:
            handle = f"{kind}_{self._token}_{len(self._handles) + 1}"
            self._issued[kind, item] = handle
            self._handles[handle] = (kind, item)
        return self._issued[kind, item]

    def resolve(self, kind: Kind, handle: str) -> str:
        """The item behind a handle of this member, or ``InvalidAction``."""
        found = self._handles.get(handle)
        if (
            found is None
            or found[0] != kind
            or (self._visible is not None and handle not in self._visible)
        ):
            raise InvalidAction(f"That is not a handle of a {kind} from an earlier result.")
        return found[1]

    def note(
        self,
        tool: str,
        status: ActionStatus,
        asked: str = "",
        found: str = "",
        keys: Iterable[str] = (),
    ) -> None:
        note = ActionNote(tool=tool, status=status, asked=asked, found=found, keys=tuple(keys))
        self._actions.append(note)

    def add_facts(self, facts: Facts, room: int) -> tuple[str, list[str]]:
        """Record as many facts as fit in ``room``; return their text and their keys."""
        names = {source.source_id: source for source in facts.sources}
        lines: list[str] = []
        keys: list[str] = []
        for n, record in enumerate(facts.records):
            key = self._key("fact", record.record_id)
            count = len(self._handles)
            line = self._fact(key, record, names)
            if len(line) + 1 > room - 40:
                self._discard_unshown(count)
                lines.append(f"[{len(facts.records) - n} more facts left out for length]")
                break
            lines.append(line)
            keys.append(key)
            room -= len(line) + 1
            again = self._records.get(key)
            kept = joined(again.record, record) if again else record
            self._records[key] = KeyedRecord(key=key, record=kept)
            for source in (names[i] for i in record.source_ids if i in names):
                before = self._sources.get(source.source_id, KeyedSource(source=source))
                self._sources[source.source_id] = before.model_copy(
                    update={"source": fuller(before.source, source)}
                )
        return "\n".join(lines), keys

    def add_sources(self, sources: list[EvidenceSource], room: int) -> tuple[str, list[str]]:
        """Record sources whose text is shown; the longest text of a source is kept."""
        room //= max(1, len(sources))
        lines, keys = [], []
        for source in sources:
            key = self._key("source", source.source_id)
            handle = self.handle("source", source.source_id)
            lines.append(f"{source_line(source, key, room=room - len(handle) - 12)} ({handle})")
            keys.append(key)
            before = self._sources.get(source.source_id)
            if before is None or len(before.source.excerpt) < len(source.excerpt):
                self._sources[source.source_id] = KeyedSource(key=key, source=source)
            elif not before.key:
                self._sources[source.source_id] = before.model_copy(update={"key": key})
        return "\n".join(lines), keys

    def list_entities(self, nodes: list[Node], room: int) -> str:
        lines = []
        for i, node in enumerate(nodes):
            count = len(self._handles)
            kinds = ", ".join(quoted(label) for label in node.labels if label != "Entity")
            summary = str(node.properties.get("summary", "")).strip()[:_SUMMARY_CHARS]
            line = (
                f"- {self.handle('entity', node.id)}: {quoted(node.name[:120])}"
                + (f" ({kinds[:120]})" if kinds else "")
                + (f": {quoted(summary)}" if summary else "")
            )
            if len(line) + 1 > room - 48:
                self._discard_unshown(count)
                lines.append(f"[{len(nodes) - i} more entities left out for length]")
                break
            room -= len(line) + 1
            lines.append(line)
        return "\n".join(lines)

    def evidence(self, ended: Ending) -> RoleEvidence:
        return RoleEvidence(
            code=self.code,
            records=tuple(self._records.values()),
            sources=tuple(self._sources.values()),
            actions=tuple(self._actions),
            ended=ended,
        )

    def _key(self, kind: str, item: str) -> str:
        number = len(self._keys) - self._given + 1
        return self._keys.setdefault((kind, item), f"{self.code}.{number}")

    def _fact(self, key: str, record: EvidenceRecord, names: dict[str, EvidenceSource]) -> str:
        ends = " -> ".join(self.handle("entity", i) for i in (record.origin_id, record.target_id))
        sources = [
            f"{self.handle('source', i)} {quoted(names[i].name)}"
            + (f" {names[i].date[:10]}" if names[i].date else "")
            for i in record.source_ids[:3]
            if i in names
        ]
        left = len(record.source_ids) + record.more_sources - len(sources)
        end = f"; sources: {', '.join(sources)}" if sources else ""
        if left:
            end += f" and {left} more" if sources else f"; sources not listed: {left}"
        end = end or "; no source is linked"
        return f"{fact_line(key, record)}\n  handles: {ends}{end}"
