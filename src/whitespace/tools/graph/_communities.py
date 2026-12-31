"""The groups of one owner's graph at one time, and the search for the right one."""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from whitespace.tools.graph._projection import ProjectedEntity, ProjectedLink, Projection

_WORD = re.compile(r"[^\W_]+")
_LABEL_NAMES = 3
_LABEL_CHARS = 60
# The usual settings of BM25, and of the sum of reciprocal ranks.
_SATURATION, _LENGTH_SHARE = 1.2, 0.75
_RANK_OFFSET = 60


@dataclass(frozen=True, slots=True)
class Community:
    """One group: its members, best connected first, and every link that touches one of them,
    those between two members first."""

    id: str
    label: str
    members: tuple[ProjectedEntity, ...]
    links: tuple[ProjectedLink, ...]


@dataclass(frozen=True, slots=True)
class Match:
    """A group found by a search, with the members and links that fit the query first."""

    community: Community
    members: tuple[ProjectedEntity, ...]
    links: tuple[ProjectedLink, ...]


class CommunityIndex:
    """All groups of one fixed copy of the graph. Nothing in it changes after it is built."""

    def __init__(
        self, projection: Projection, groups: Iterable[Iterable[str]], fingerprint: str
    ) -> None:
        self.owner = projection.owner
        self.fingerprint = fingerprint
        self._names = {entity.uuid: entity.name for entity in projection.entities}
        self._home: dict[str, str] = {}
        for members in groups:
            ordered = sorted(members)
            key = hashlib.sha256("\n".join(ordered).encode()).hexdigest()[:16]
            self._home.update(dict.fromkeys(ordered, key))
        self._communities = self._build(projection)
        self._postings: dict[str, dict[str, int]] = defaultdict(dict)
        self._lengths: dict[str, int] = {}
        for community in self._communities.values():
            words = Counter(_community_words(community))
            self._lengths[community.id] = words.total()
            for word, count in words.items():
                self._postings[word][community.id] = count

    def __len__(self) -> int:
        return len(self._communities)

    def get(self, community_id: str) -> Community | None:
        return self._communities.get(community_id)

    def name(self, entity: str) -> str:
        return self._names.get(entity, "")

    def search(self, query: str, hits: Sequence[str], *, limit: int) -> list[Match]:
        """The groups whose words fit ``query`` or that hold one of ``hits``, best first.

        ``hits`` are entities that a search by meaning found, best first. The two orders are
        joined by the sum of their reciprocal ranks.
        """
        words = set(_words(query))
        scores: dict[str, float] = defaultdict(float)
        for rank, key in enumerate(self._by_words(words), 1):
            scores[key] += 1 / (_RANK_OFFSET + rank)
        nearest: dict[str, int] = {}
        for rank, entity in enumerate(hits, 1):
            if entity in self._home:
                nearest.setdefault(self._home[entity], rank)
        for key, rank in nearest.items():
            scores[key] += 1 / (_RANK_OFFSET + rank)
        best = sorted(scores, key=lambda key: (-scores[key], key))[:limit]
        place = {entity: rank for rank, entity in reversed(list(enumerate(hits)))}
        return [self._match(self._communities[key], words, place) for key in best]

    def _build(self, projection: Projection) -> dict[str, Community]:
        members: dict[str, list[ProjectedEntity]] = defaultdict(list)
        inner: dict[str, list[ProjectedLink]] = defaultdict(list)
        outer: dict[str, list[ProjectedLink]] = defaultdict(list)
        degree: Counter[str] = Counter()
        for link in projection.links:
            degree.update((link.source, link.target))
            homes = {self._home[link.source], self._home[link.target]}
            for home in homes:
                (inner if len(homes) == 1 else outer)[home].append(link)
        for entity in projection.entities:
            members[self._home[entity.uuid]].append(entity)
        built = {}
        for key in sorted(members):
            ordered = sorted(members[key], key=lambda e: (-degree[e.uuid], e.name, e.uuid))
            named = [entity.name[:_LABEL_CHARS] for entity in ordered if entity.name.strip()]
            built[key] = Community(
                id=key,
                label=", ".join(named[:_LABEL_NAMES]),
                members=tuple(ordered),
                links=(*inner[key], *outer[key]),
            )
        return built

    def _by_words(self, words: set[str]) -> list[str]:
        """The groups that hold one of ``words``, by BM25, then by their IDs."""
        total = len(self._communities)
        average = sum(self._lengths.values()) / total if total else 0.0
        scores: dict[str, float] = defaultdict(float)
        for word in sorted(words):
            postings = self._postings.get(word, {})
            weight = math.log(1 + (total - len(postings) + 0.5) / (len(postings) + 0.5))
            for key, count in postings.items():
                share = 1 - _LENGTH_SHARE + _LENGTH_SHARE * self._lengths[key] / average
                scores[key] += weight * count * (_SATURATION + 1) / (count + _SATURATION * share)
        return sorted(scores, key=lambda key: (-scores[key], key))

    def _match(self, community: Community, words: set[str], place: dict[str, int]) -> Match:
        def common(*texts: str) -> int:
            return len(words.intersection(_words(" ".join(texts))))

        return Match(
            community,
            tuple(
                sorted(
                    community.members,
                    key=lambda e: (place.get(e.uuid, len(place)), -common(e.name)),
                )
            ),
            tuple(sorted(community.links, key=lambda k: -common(k.relation, k.fact))),
        )


def _community_words(community: Community) -> Iterable[str]:
    for member in community.members:
        yield from _words(member.name)
    for link in community.links:
        yield from _words(link.relation)
        yield from _words(link.fact)


def _words(text: str) -> list[str]:
    return _WORD.findall(text.casefold())
