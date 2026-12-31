"""An ideator's own look at the knowledge graph for the selected needs, before it drafts."""

from __future__ import annotations

from typing import Any

from whitespace.agents._citations import cited_keys, shown_keys, with_known_keys, without_keys
from whitespace.agents._council_exploration import ExplorationSession, Explored, explore
from whitespace.agents._council_playbook import council_guidance
from whitespace.agents._evidence_build import joined
from whitespace.agents._evidence_text import quoted
from whitespace.agents._evidence_view import render_pack
from whitespace.agents._graph_evidence import clip
from whitespace.agents._ideation_evidence import PreparedIdeation
from whitespace.agents._private_text import safe_label
from whitespace.agents._role_evidence import trim
from whitespace.agents.council._helpers import format_needs, format_profile
from whitespace.agents.council._idea_prompts import EXPLORE_PROMPT
from whitespace.models.router import ModelRouter
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.idea import CandidateIdea
from whitespace.schemas.profile import ProfessionalProfile

_TEMPERATURE = 0.7
_HINTS_PER_NEED = 4
_HINT_CHARS = 100
_HINTS_CHARS = 4_000
_CLOSING_CHARS = 1_500
_CLOSING = "\n\nYour own summary of this exploration, which is not evidence:\n"


async def explore_needs(
    router: ModelRouter,
    role: str,
    session: ExplorationSession,
    needs: list[UnmetNeed],
    graph_context: str,
    profile: ProfessionalProfile,
) -> Explored:
    """Let the ideator follow its own leads from the needs and the evidence found for them."""
    sections = [
        f"## SELECTED NEEDS\n\n{format_needs(needs)}",
        f"## GRAPH CONTEXT\n\n{graph_context}",
        f"## SOURCE HINTS\n\n{source_hints(needs)}",
        f"## USER PROFILE\n\n{format_profile(profile)}",
    ]
    return await explore(
        router,
        session,
        role=role,
        system_prompt=f"{EXPLORE_PROMPT}\n\n{council_guidance(example='I1.3')}",
        user_prompt="\n\n".join(sections),
        temperature=_TEMPERATURE,
    )


def own_view(prepared: PreparedIdeation, seen: Explored) -> str:
    """The evidence for the needs with the ideator's own records, and the earlier ideas."""
    closing = _CLOSING + clip(seen.closing, _CLOSING_CHARS)[0] if seen.closing else ""
    view = render_pack(prepared.pack, [seen.evidence], reserve=len(closing))
    closing = with_known_keys(closing, shown_keys(view) | seen.evidence.keys)
    return view + closing + prepared.negatives


def checked_draft(
    ideas: list[CandidateIdea], view: str, prepared: PreparedIdeation, seen: Explored | None
) -> tuple[list[CandidateIdea], dict[str, Any]]:
    """The ideas without keys that the ideator was not shown, and what it saw itself.

    The records that the ideas cite come first. A fact that every ideator was given is kept
    here only when this one also saw a name, a source or its text that the others were not given.
    """
    known = shown_keys(view) | (seen.evidence.keys if seen else frozenset())
    ideas = [
        idea.model_copy(update={"description": with_known_keys(idea.description, known)})
        for idea in ideas
    ]
    if seen is None:
        return ideas, {}
    own = {item.key: item.record for item in seen.evidence.records}
    read = {source.source_id for source in prepared.pack.sources if source.excerpt}
    new = {i.source.source_id for i in seen.evidence.sources if i.source.excerpt} - read
    given = {
        item.key
        for item in prepared.pack.records
        if (found := own.get(item.key)) is None
        or (joined(item.record, found) == item.record and not new.intersection(found.source_ids))
    }
    cited = {key for idea in ideas for key in cited_keys(idea.description)}
    return ideas, trim(seen.evidence, cited, elsewhere=given).model_dump(mode="json")


def source_hints(needs: list[UnmetNeed]) -> str:
    """Short labels from each need's provenance, without private text or keys of earlier runs."""
    lines: list[str] = []
    room = _HINTS_CHARS
    for position, need in enumerate(needs, 1):
        labels = [safe_label(without_keys(entry)) for entry in need.provenance]
        labels = [quoted(clip(label, _HINT_CHARS)[0]) for label in labels if label]
        if not labels:
            continue
        line = f"- Need {position}: {'; '.join(dict.fromkeys(labels[:_HINTS_PER_NEED]))}"
        if len(line) + 1 > room - 40:
            lines.append("- [hints for later needs left out for length]")
            break
        lines.append(line)
        room -= len(line) + 1
    return "\n".join(lines) or "(none)"
