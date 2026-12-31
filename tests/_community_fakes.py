"""Groups of entities, a model that explains them, and the run that they belong to."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from typing import Any

from whitespace.agents._community_store import CouncilScope
from whitespace.tools.graph._communities import CommunityIndex
from whitespace.tools.graph._projection import ProjectedEntity, ProjectedLink, Projection

SCOPE = CouncilScope(owner="u1", job="job-1", council="gap", call="gap")


def projected_link(
    uuid: str, source: str, target: str, fact: str, relation: str = "RELATES"
) -> ProjectedLink:
    return ProjectedLink(
        uuid=uuid,
        relation=relation,
        source=source,
        target=target,
        fact=fact,
        episodes=(),
        valid_at="",
        invalid_at="",
        expired_at="",
        created_at="",
    )


def pairs_index(count: int, *, alone: int = 0) -> CommunityIndex:
    """``count`` groups of two linked entities, then ``alone`` entities without a link."""
    entities, links, groups = [], [], []
    for n in range(count):
        a, b = f"a{n:02}", f"b{n:02}"
        entities += [ProjectedEntity(uuid=a, name=f"Alpha {n}")]
        entities += [ProjectedEntity(uuid=b, name=f"Beta {n}")]
        links.append(projected_link(f"link-{n:02}", a, b, f"Alpha {n} limits Beta {n}."))
        groups.append((a, b))
    for n in range(alone):
        entities.append(ProjectedEntity(uuid=f"z{n:02}", name=f"Lone {n}"))
        groups.append((f"z{n:02}",))
    projection = Projection(
        owner="u1", as_of="2026-01-01", entities=tuple(entities), links=tuple(links)
    )
    return CommunityIndex(projection, groups, projection.fingerprint())


def answer(
    name: str = "A cluster", summary: str = "One limits the other.", facts: Any = ("F1",)
) -> str:
    return json.dumps({"name": name, "summary": summary, "facts": list(facts)})


class Explainer:
    """A model that answers each request through ``reply``; it records what it was sent."""

    def __init__(self, reply: Callable[[str], Any] | None = None) -> None:
        self._reply = reply or (lambda _text: answer())
        self.requests: list[str] = []

    async def call(self, *, role: str, messages: list[dict[str, Any]], **values: Any) -> Any:
        assert role == "generator"
        values["guard"].check()
        self.requests.append(messages[-1]["content"])
        await asyncio.sleep(0)
        reply = self._reply(messages[-1]["content"])
        if asyncio.iscoroutine(reply):
            reply = await reply
        if isinstance(reply, Exception):
            raise reply
        return {"content": reply, "input_tokens": 100, "output_tokens": 20, "tool_calls": []}


def handles(text: str, kind: str) -> list[str]:
    return list(dict.fromkeys(re.findall(rf"{kind}_[0-9a-f]{{6}}_\d+", text)))
