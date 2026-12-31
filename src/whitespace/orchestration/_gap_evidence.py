"""The evidence that each step of the gap council's judgment reads, within fixed lengths."""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence

from whitespace.agents._role_evidence import ROLE_CHARS, render_role
from whitespace.orchestration._council_common import build_flag_evidence
from whitespace.orchestration._gap_council_state import GapCouncilState
from whitespace.orchestration._saved_records import saved_records
from whitespace.orchestration._trail_rendering import (
    build_exploration_context,
    build_gap_references,
    render_trail,
)
from whitespace.schemas.critique import CandidateLike
from whitespace.tools.dedup import SemanticDeduplicator

_EVIDENCE_CHARS = 40_000
_RECORD_CHARS = 12_000
_FLAG_CHARS = 2_000
_FINDING_START = re.compile(r"\n(?=- \[F\d+\] )")


def record_keys(state: GapCouncilState) -> frozenset[str]:
    """Every key that a citation of a graph record can name."""
    records = saved_records(state.get("evidence_by_role", {}))
    return frozenset(key for evidence in records.values() for key in evidence.keys)


async def member_context(
    role: str,
    state: GapCouncilState,
    own: Sequence[CandidateLike],
    scorer: SemanticDeduplicator,
) -> str:
    """What ``role`` itself saw in the graph: its saved records, or its transcript without them."""
    evidence = saved_records(state.get("evidence_by_role", {})).get(role)
    if evidence is not None:
        return render_role(evidence)
    transcript = state.get("findings_by_role", {}).get(role, "")
    return await render_trail(transcript, build_gap_references(list(own)), scorer)


async def council_evidence(
    roles: Collection[str],
    state: GapCouncilState,
    candidates_by_role: dict[str, list[CandidateLike]],
    scorer: SemanticDeduplicator,
    *,
    flags: bool,
) -> str:
    """Findings, notes on similar earlier work, and what ``roles`` saw, within one length.

    The findings receive what the other two parts do not use.
    """
    saved = saved_records(state.get("evidence_by_role", {}))
    structured = sorted(role for role in roles if role in saved)
    limit = min(ROLE_CHARS, _RECORD_CHARS // max(1, len(structured)) - 2)
    seen = "".join(f"\n\n{render_role(saved[role], limit)}" for role in structured)
    seen += await build_exploration_context(
        {role for role in roles if role not in saved},
        state.get("findings_by_role", {}),
        candidates_by_role,
        scorer,
    )
    seen = seen[:_RECORD_CHARS]
    notes = ""
    if flags:
        notes = _whole_lines(build_flag_evidence(state.get("gate_flags", {})), _FLAG_CHARS)
    room = _EVIDENCE_CHARS - len(notes) - len(seen)
    return _whole_findings(state["findings_text"], room) + notes + seen


def _whole_findings(text: str, room: int) -> str:
    """As many complete findings from the start of ``text`` as fit, and how many are left out."""
    if len(text) <= room:
        return text
    findings = _FINDING_START.split(text)
    end = "\n[{} more findings left out for length]"
    room -= len(end.format(len(findings)))
    kept: list[str] = []
    for finding in findings:
        if len(finding) + 1 > room:
            break
        kept.append(finding)
        room -= len(finding) + 1
    if not kept:
        return findings[0][: max(0, room)] + "\n[cut off for length]"
    return "\n".join(kept) + end.format(len(findings) - len(kept))


def _whole_lines(text: str, room: int) -> str:
    if len(text) <= room:
        return text
    end = "\n[more left out for length]"
    return text[: text.rfind("\n", 0, room - len(end))] + end
