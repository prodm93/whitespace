"""Decision step and result helpers for the SaaS durable orchestrator.

These functions are pure enough to unit-test independently of the SDK.
"""

from __future__ import annotations

from typing import Any

from _decisions import selection_ids

from whitespace.agents._orchestrator_session import format_analysis_status, resolve_outcome


def build_initial_session(
    payload: dict[str, Any],
    prior: dict[str, Any],
    upload_manifest: dict[str, dict[str, Any]],
    user_selected_titles: list[str],
    fresh_start: bool,
) -> dict[str, Any]:
    """Assemble the initial orchestrator session from request payload and rehydrated metadata."""
    supplied_domain = payload.get("domain")
    has_supplied_domain = isinstance(supplied_domain, str) and bool(supplied_domain.strip())
    domain = supplied_domain if has_supplied_domain else prior.get("domain", "")
    prior_needs = list(prior.get("needs", []))
    prior_titles = list(prior.get("need_titles", [])) or [n["title"] for n in prior_needs]
    prior_count = int(prior.get("needs_count", len(prior_needs) or len(prior_titles)))
    restarting_saved = (
        fresh_start
        and payload.get("gap_run_id") == prior.get("gap_run_id")
        and bool(payload.get("gap_run_id"))
    )
    saved_choice = prior.get("keep_findings", False) if restarting_saved else False
    gap_requested = bool(
        has_supplied_domain
        or payload.get("doc_paths")
        or payload.get("profile_paths")
        or fresh_start
    )
    return {
        "profile": prior.get("profile"),
        "has_profile": bool(
            prior.get("has_profile") or prior.get("profile") or prior.get("profile_ref")
        ),
        "profile_ref": prior.get("profile_ref"),
        "profile_paths": list(payload.get("profile_paths", [])),
        "domain": domain,
        "domain_ref": None if has_supplied_domain else prior.get("domain_ref"),
        "doc_paths": list(payload.get("doc_paths", [])),
        "upload_manifest": upload_manifest,
        "keep_findings": payload.get("keep_findings", saved_choice) is True,
        "retention_confirmed": "keep_findings" in payload or fresh_start,
        "needs": prior_needs,
        "need_titles": prior_titles,
        "needs_count": prior_count,
        "needs_ref": prior.get("needs_ref"),
        "needs_rehydrated": bool(
            prior_needs or prior.get("needs_ref") or prior_titles or prior_count
        ),
        "gap_requested": gap_requested,
        "selection_only": bool(user_selected_titles) and not gap_requested,
        "gap_run_id": prior.get("gap_run_id", ""),
        "user_selected_titles": user_selected_titles,
        "proposals": [],
        "proposals_refs": [],
        "proposal_titles": [],
        "proposal_count": 0,
        "blocked_reason": None,
        "gap_analysis_ran": False,
        "query_answered": False,
        "ideation_ran": False,
        "limit_reached": False,
    }


def _compute_status(session: dict[str, Any]) -> str:
    has_profile = bool(
        session.get("has_profile") or session.get("profile") or session.get("profile_ref")
    )
    titles = session.get("need_titles") or [n["title"] for n in session.get("needs", [])]
    domain = session.get("domain") or (
        "saved domain" if session.get("domain_ref") else "not staged"
    )
    selected = selection_ids(session.get("user_selected_titles", []))
    proposals_count = int(session.get("proposal_count", len(session.get("proposals", []))))
    return format_analysis_status(
        has_profile=has_profile,
        profile_count=len(session.get("profile_paths", [])),
        domain=domain,
        keep_findings=session.get("keep_findings", False),
        document_count=len(session.get("doc_paths", [])),
        titles=titles,
        selected=list(selected),
        proposal_count=proposals_count,
        use_ids=True,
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
