"""Tool dispatch for the durable pipeline handler."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from _actions import (
    _extract_profile_action,
    _query_action,
)
from _artifacts import bounded_summary
from _budget import SLICE_FLOOR_SECONDS, run_slices, run_unit
from _gap_step import _handle_gap_analysis
from _ideation_step import _handle_ideation
from _loop import _compute_status
from _reservation_state import ReservationMode
from aws_durable_execution_sdk_python import DurableContext


@dataclass
class ToolResult:
    """Return value from a single tool dispatch."""

    result: str
    gap_ran: bool = False
    reservation_done: bool = False


def dispatch_tool(
    call: dict[str, Any],
    session: dict[str, Any],
    context: DurableContext,
    job_id: str,
    user_id: str,
    fresh_start: bool,
    reservation_mode: ReservationMode | None,
    gap_analysis_ran: bool,
    loop_index: int,
    call_index: int,
) -> ToolResult:
    """Route a single tool call, the ``call_index``-th of loop turn ``loop_index``."""
    name: str = call["name"]
    args: dict[str, Any] = call.get("arguments", {})

    if name == "get_status":
        return ToolResult(result=_compute_status(session))

    if name == "stage":
        return _handle_stage(session, args)

    if name == "extract_profile":
        return _handle_extract_profile(session, context, job_id)

    if name == "run_gap_analysis":
        return _handle_gap(
            session,
            context,
            job_id,
            user_id,
            fresh_start,
            reservation_mode,
            gap_analysis_ran,
        )

    if name == "run_ideation":
        call_id = f"{loop_index}-{call_index}"
        return ToolResult(
            result=_handle_ideation(session, context, args, job_id, fresh_start, call_id)
        )

    if name == "query_knowledge_graph":
        q = str(args.get("question", ""))

        async def _run_query(_deadline: Any, question: str = q) -> dict[str, Any]:
            return {"answer": await _query_action(question)}

        out = run_unit(
            context,
            f"query-{loop_index}-{call_index}",
            _run_query,
            floor=SLICE_FLOOR_SECONDS,
        )
        if q:
            session["query_answered"] = True
        return ToolResult(result=str(out["answer"]))

    return ToolResult(result=f"Unknown tool: {name}")


def _handle_stage(session: dict[str, Any], args: dict[str, Any]) -> ToolResult:
    if session.get("selection_only"):
        return ToolResult(
            result="Cannot stage gap analysis on a selection-only request. Call run_ideation."
        )
    domain = str(args.get("domain", ""))
    if not domain:
        return ToolResult(result="domain is required.")
    session["domain"] = domain
    session["domain_ref"] = None
    if not session.get("retention_confirmed"):
        session["keep_findings"] = args.get("keep_findings") is True
    session["gap_requested"] = True
    session["blocked_reason"] = None
    return ToolResult(
        result=f"Staged: domain={domain!r}, keep_findings={session['keep_findings']}.",
    )


def _handle_extract_profile(
    session: dict[str, Any],
    context: DurableContext,
    job_id: str = "",
) -> ToolResult:
    if session.get("selection_only"):
        return ToolResult(
            result="Cannot extract a profile on a selection-only request. Call run_ideation."
        )
    s_snap = dict(session)
    slices = run_slices(
        context,
        "extract_profile",
        lambda b, d, s=s_snap, jid=job_id: _extract_profile_action(
            s, job_id=jid, before=b, deadline=d
        ),
    )
    action = slices[-1]
    session.update(action["session_updates"])
    return ToolResult(result=action["summary"])


def _handle_gap(
    session: dict[str, Any],
    context: DurableContext,
    job_id: str,
    user_id: str,
    fresh_start: bool,
    reservation_mode: ReservationMode | None,
    gap_analysis_ran: bool,
) -> ToolResult:
    if session.get("selection_only"):
        return ToolResult(
            result="Cannot run gap analysis on a selection-only request. Call run_ideation."
        )
    if gap_analysis_ran:
        titles = session.get("need_titles") or [x["title"] for x in session.get("needs", [])]
        count = int(session.get("needs_count", len(titles)))
        return ToolResult(
            result=bounded_summary(
                f"Gap analysis already ran this job. {count} gaps: {'; '.join(titles)}"
            ),
        )
    gap_result = _handle_gap_analysis(
        context,
        session,
        job_id,
        user_id,
        fresh_start,
        reservation_mode,
    )
    return ToolResult(
        result=gap_result["summary"],
        gap_ran=gap_result["ran"],
        reservation_done=bool(gap_result.get("reservation_done")),
    )
