"""Deterministic merging of partial profiles extracted from streamed document batches."""

from __future__ import annotations

from whitespace.schemas.profile import ProfessionalProfile, ProjectSummary


def _merge_strings(existing: list[str], incoming: list[str]) -> list[str]:
    seen = {item.strip().lower() for item in existing if item.strip()}
    merged = list(existing)
    for item in incoming:
        key = item.strip().lower()
        if key and key not in seen:
            seen.add(key)
            merged.append(item)
    return merged


def _normalise_text(text: str) -> str:
    return " ".join(text.split()).casefold()


def _merge_description(existing: str, incoming: str) -> str:
    statements: list[str] = []
    seen: set[str] = set()
    for block in (existing, incoming):
        for raw_line in block.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            key = _normalise_text(line)
            if key not in seen:
                seen.add(key)
                statements.append(line)
    return "\n".join(statements)


def _unnamed_key(proj: ProjectSummary) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    desc = tuple(_normalise_text(line) for line in proj.description.splitlines() if line.strip())
    techs = tuple(sorted({_normalise_text(t) for t in proj.technologies if t.strip()}))
    outcomes = tuple(sorted({_normalise_text(o) for o in proj.outcomes if o.strip()}))
    return desc, techs, outcomes


def _has_substance(proj: ProjectSummary) -> bool:
    return bool(
        proj.description.strip()
        or any(t.strip() for t in proj.technologies)
        or any(o.strip() for o in proj.outcomes)
    )


def _merge_projects(
    existing: list[ProjectSummary], incoming: list[ProjectSummary]
) -> list[ProjectSummary]:
    by_key: dict[str, int] = {}
    unnamed_seen: set[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = set()
    merged: list[ProjectSummary] = []
    for proj in existing:
        key = _normalise_text(proj.name)
        if key:
            by_key[key] = len(merged)
            merged.append(proj)
        elif _has_substance(proj):
            ukey = _unnamed_key(proj)
            if ukey not in unnamed_seen:
                unnamed_seen.add(ukey)
                merged.append(proj)
    for proj in incoming:
        key = _normalise_text(proj.name)
        if not key:
            if _has_substance(proj):
                ukey = _unnamed_key(proj)
                if ukey not in unnamed_seen:
                    unnamed_seen.add(ukey)
                    merged.append(proj)
            continue
        if key not in by_key:
            by_key[key] = len(merged)
            merged.append(proj)
            continue
        idx = by_key[key]
        prev = merged[idx]
        merged[idx] = ProjectSummary(
            name=prev.name,
            description=_merge_description(prev.description, proj.description),
            technologies=_merge_strings(prev.technologies, proj.technologies),
            outcomes=_merge_strings(prev.outcomes, proj.outcomes),
        )
    return merged


def merge_profiles(
    current: ProfessionalProfile | None, incoming: ProfessionalProfile
) -> ProfessionalProfile:
    """Combine two partial profiles without dropping unique facts."""
    if current is None:
        return incoming
    years_candidates = [
        y for y in (current.years_experience, incoming.years_experience) if y is not None
    ]
    return ProfessionalProfile(
        hard_skills=_merge_strings(current.hard_skills, incoming.hard_skills),
        domain_knowledge=_merge_strings(current.domain_knowledge, incoming.domain_knowledge),
        methodologies=_merge_strings(current.methodologies, incoming.methodologies),
        past_projects=_merge_projects(current.past_projects, incoming.past_projects),
        publication_topics=_merge_strings(current.publication_topics, incoming.publication_topics),
        years_experience=max(years_candidates) if years_candidates else None,
    )
