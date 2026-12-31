"""A gap identifier's own look at the knowledge graph, before it concludes."""

from __future__ import annotations

from whitespace.agents._council_exploration import MAX_ACTIONS, ExplorationSession, explore
from whitespace.agents._council_playbook import council_guidance
from whitespace.agents._role_evidence import RoleEvidence, render_role, trim
from whitespace.agents._tool_loop import Toolkit, run_tool_loop
from whitespace.agents.council._gap_prompts import EXPLORE_PROMPT
from whitespace.models.router import ModelRouter

# The member reads more of its own records than the others do of them.
_OWN_RECORD_CHARS = 16_000
_TEMPERATURE = 0.7


async def explore_graph(
    router: ModelRouter,
    role: str,
    user_prompt: str,
    *,
    session: ExplorationSession | None,
    toolkit: Toolkit | None,
) -> tuple[str, RoleEvidence | None]:
    """What the graph showed, as text for the conclusion, and the records behind it.

    With a ``session`` the member uses its tools and time limit. Without one it uses
    ``toolkit``, and there is only the transcript.
    """
    prompt = f"{EXPLORE_PROMPT}\n\n{council_guidance()}"
    if session is not None:
        seen = await explore(
            router,
            session,
            role=role,
            system_prompt=prompt,
            user_prompt=user_prompt,
            temperature=_TEMPERATURE,
        )
        text = render_role(trim(seen.evidence, (), _OWN_RECORD_CHARS), _OWN_RECORD_CHARS)
        if seen.closing:
            text += "\n\nYour own summary of this exploration, which is not evidence:\n"
            text += seen.closing
        return text, seen.evidence
    if toolkit is None:
        raise ValueError("A gap identifier needs a session or a toolkit; pass one of them")
    text = await run_tool_loop(
        router,
        role=role,
        system_prompt=prompt,
        user_prompt=user_prompt,
        toolkit=toolkit,
        max_tool_calls=MAX_ACTIONS,
        temperature=_TEMPERATURE,
    )
    return text, None
