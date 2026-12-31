"""The limits on explanations of entity groups: their defaults, their checks and their use."""

from __future__ import annotations

import json
from typing import Any

import pytest
from _community_fakes import Explainer, handles
from _gap_traversal_helpers import linked
from _small_graph import cooling_graph
from pydantic import ValidationError

from whitespace.agents._community_claims import DescriptionPolicy
from whitespace.agents._community_context import prepare_communities
from whitespace.agents._community_store import MemoryStore
from whitespace.agents._council_explorer import build_explorer
from whitespace.config import Config


def _config(**values: Any) -> Config:
    return Config(_env_file=None, graphiti_namespace="u1", **values)


class _Kept(MemoryStore):
    """Remembers the policy that is saved before the first explanation."""

    policy: DescriptionPolicy | None = None

    async def create(self, name: str, text: str) -> bool:
        if '"per_role"' in text:
            self.policy = DescriptionPolicy(**json.loads(text)["policy"])
        return await super().create(name, text)


async def _policy(config: Config) -> DescriptionPolicy | None:
    """The policy that a council run saves when its first member asks for an explanation."""
    tools, store, model = cooling_graph().tools(), _Kept(), Explainer()
    explorer = build_explorer(config, tools, model)  # type: ignore[arg-type]
    scope = explorer.scope("gap", "job-1", "gap")
    groups = await prepare_communities(tools, scope, MemoryStore(), group=linked)
    async with explorer.sessions(["G1", "G2"], scope, store, groups) as sessions:
        actions = sessions["G2"].actions
        found = await actions.dispatch("search_communities", {"query": "heat"})
        assert store.policy is None
        await actions.dispatch("describe_community", {"community": handles(found, "community")[0]})
    assert len(model.requests) == 1
    return store.policy


async def test_without_settings_a_council_has_twelve_and_a_member_four() -> None:
    assert await _policy(_config()) == DescriptionPolicy(limit=12, per_role=4)


async def test_the_settings_of_the_environment_are_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COMMUNITY_DESCRIPTION_LIMIT", "5")
    monkeypatch.setenv("COMMUNITY_DESCRIPTION_LIMIT_PER_ROLE", "5")

    assert await _policy(_config()) == DescriptionPolicy(limit=5, per_role=5)


@pytest.mark.parametrize("name", ["limit", "limit_per_role"])
@pytest.mark.parametrize("value", [0, -1, None, "", "many", 2.5])
def test_a_limit_that_is_not_a_positive_whole_number_is_refused(name: str, value: Any) -> None:
    with pytest.raises(ValidationError):
        _config(**{f"community_description_{name}": value})


def test_a_member_cannot_have_more_than_the_council() -> None:
    with pytest.raises(ValidationError, match=r"limit_per_role \(4\) must not be above"):
        _config(community_description_limit=3)
