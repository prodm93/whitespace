"""Decision step and result helpers for the SaaS durable orchestrator.

These functions are pure enough to unit-test independently of the SDK.
"""

from __future__ import annotations

from typing import Any

from _runtime import get_pipeline

from whitespace.agents._orchestrator_session import resolve_outcome
from whitespace.agents._orchestrator_tool_defs import TOOL_DEFINITIONS


async def _decide(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Call the model for one orchestrator turn; return the decision."""
    pipeline = get_pipeline()
    resp = await pipeline.router.call(
        role="orchestrator",
        messages=messages,
        temperature=0.2,
        tools=TOOL_DEFINITIONS,
    )
    tool_calls = resp.get("tool_calls") or []
    if not tool_calls:
        return {"type": "stop", "content": resp.get("content", "")}
    return {
        "type": "tool_call",
        "content": resp.get("content", ""),
        "tool_calls": tool_calls,
    }


def _compute_status(session: dict[str, Any]) -> str:
    needs = session.get("needs", [])
    return (
        f"profile: {'ready' if session.get('profile') else 'MISSING'}\n"
        f"profile paths staged: {len(session.get('profile_paths', []))}\n"
        f"domain: {session.get('domain') or 'not staged'}\n"
        f"keep_findings: {session.get('keep_findings', False)}\n"
        f"domain docs staged: {len(session.get('doc_paths', []))}\n"
        f"gap results: {[n['title'] for n in needs] or 'none yet'}\n"
        f"user-selected gaps: {session.get('user_selected_titles') or 'none'}\n"
        f"proposals: {len(session.get('proposals', []))}"
    )


def _compute_final_result(session: dict[str, Any]) -> dict[str, Any]:
    proposals = session.get("proposals", [])
    has_proposals = bool(
        proposals or session.get("proposals_refs") or session.get("proposal_count")
    )
    needs_rehydrated = bool(session.get("needs_rehydrated", False))
    needs = [] if needs_rehydrated else session.get("needs", [])
    has_needs = (not needs_rehydrated) and bool(
        needs
        or session.get("needs_ref")
        or session.get("need_titles")
        or session.get("needs_count")
    )
    gap_requested = (
        bool(session["gap_requested"])
        if "gap_requested" in session
        else bool(session.get("domain") or session.get("doc_paths") or session.get("profile_paths"))
    )
    status, reason = resolve_outcome(
        has_pending_questions=False,
        has_proposals=has_proposals,
        has_fresh_needs=has_needs,
        blocked_reason=session.get("blocked_reason"),
        needs_rehydrated=needs_rehydrated,
        gap_requested=gap_requested,
        ideation_requested=bool(session.get("user_selected_titles")),
        gap_analysis_ran=bool(session.get("gap_analysis_ran")),
        ideation_ran=bool(session.get("ideation_ran")),
        query_answered=bool(session.get("query_answered")),
        limit_reached=bool(session.get("limit_reached")),
    )
    return {
        "needs": needs,
        "proposals": proposals,
        "status": status,
        "reason": reason,
    }
