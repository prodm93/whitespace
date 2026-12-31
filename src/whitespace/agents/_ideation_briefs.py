"""One bounded graph query for each distinct selected need.

A query holds the need's own technical text and the skills that the need and the profile
both state. Credentials, file paths and addresses inside a field are left out.
"""

from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel, ConfigDict

from whitespace.agents._private_text import normalised, without_private
from whitespace.schemas.gap import UnmetNeed
from whitespace.schemas.profile import ProfessionalProfile

QUERY_CHARS = 512
_TITLE, _LIMITATION, _DESCRIPTION, _CURRENT, _SKILLS = range(5)
_CAPS = (90, 160, 130, 85, 40)


class NeedBrief(BaseModel):
    """A distinct need: its identity, its one-based places in the selection and its query."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    identity: str
    positions: tuple[int, ...]
    query: str


class SearchPlan(BaseModel):
    """Every selected place, as part of one search or as unusable."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    total: int
    briefs: tuple[NeedBrief, ...]
    unusable: tuple[int, ...] = ()

    @property
    def digest(self) -> str:
        return _digest(self.model_dump(mode="json"))


def build_briefs(needs: list[UnmetNeed], profile: ProfessionalProfile) -> SearchPlan:
    """Plan one search per distinct need, in the order of the selection.

    Only needs whose full normalised text is identical share a search. A need with no
    technical text of its own is unusable; skills alone are no substitute.
    """
    known = {
        normalised(skill).casefold()
        for skill in (*profile.hard_skills, *profile.methodologies, *profile.domain_knowledge)
    }
    places: dict[str, list[int]] = {}
    queries: dict[str, str] = {}
    unusable: list[int] = []
    for position, need in enumerate(needs, 1):
        fields = [need.title, need.why_unmet, need.description, need.current_state]
        skills = _shared_skills(need.matching_skills, known)
        identity = _digest([*map(normalised, fields), list(map(normalised, skills))])
        if identity not in queries:
            queries[identity] = _query([without_private(text) for text in fields], skills)
        if queries[identity]:
            places.setdefault(identity, []).append(position)
        else:
            unusable.append(position)
    briefs = tuple(
        NeedBrief(identity=identity, positions=tuple(positions), query=queries[identity])
        for identity, positions in places.items()
    )
    return SearchPlan(total=len(needs), briefs=briefs, unusable=tuple(unusable))


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode("utf-8")).hexdigest()


def _shared_skills(skills: list[str], known: set[str]) -> list[str]:
    """The skills that the profile has too, once each and as they were written."""
    shared: dict[str, str] = {}
    for skill in skills:
        name = normalised(skill).casefold()
        if name and name in known:
            shared.setdefault(name, skill)
    return list(shared.values())


def _query(fields: list[str], skills: list[str]) -> str:
    """Join the fields within their shares; the limitation, then the description, take what
    the others leave."""
    if not any(char.isalnum() for text in fields for char in text):
        return ""
    texts = [*fields, _joined_skills(skills)]
    parts = [_trimmed(text, cap) for text, cap in zip(texts, _CAPS, strict=True)]
    for index in (_LIMITATION, _DESCRIPTION):
        room = QUERY_CHARS - len(_joined(parts))
        parts[index] = _trimmed(texts[index], len(parts[index]) + room)
    return _joined(parts)


def _joined(parts: list[str]) -> str:
    return " ".join(part for part in parts if part)


def _joined_skills(skills: list[str]) -> str:
    """As many whole skills as fit, in the need's order."""
    text = ""
    for skill in filter(None, map(without_private, skills)):
        longer = f"{text}, {skill}" if text else skill
        if len(longer) <= _CAPS[_SKILLS]:
            text = longer
    return text


def _trimmed(text: str, cap: int) -> str:
    """At most ``cap`` characters, ending at a word where there is one to end at."""
    if len(text) <= cap:
        return text
    cut = text[:cap]
    if text[cap] != " ":
        cut = cut.rpartition(" ")[0] or cut
    return cut.rstrip()
