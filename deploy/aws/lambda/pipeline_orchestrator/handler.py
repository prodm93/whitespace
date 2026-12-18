"""SaaS analysis pipeline as a Lambda durable function.

Request 1 runs analysis, persists gaps. Request 2 rehydrates and ideates.
LLM decisions are named steps (replay-compliance); session state
accumulates from step return values only.
"""

from __future__ import annotations

import logging
from typing import Any

from _actions import _rehydrate
from _artifacts import publish_and_bound
from _budget import SLICE_FLOOR_SECONDS, run_sync_unit, run_unit
from _decisions import _decide
from _dispatch import dispatch_tool
from _failure import handle_failure, handle_reservation_error
from _job_state import _publish
from _loop import _compute_final_result
from _reservation_ops import _release_reservation, _validate_usage_config
from _reservation_state import (
    _USER_FACING_ERROR,
    ReservationMode,
    ReservationStateError,
    _validate_and_start,
)
from _runtime import finish_run, open_run, run
from _uploads import UploadPathError, check_upload_sizes, owned_keys, upload_keys
from aws_durable_execution_sdk_python import DurableContext, durable_execution

from whitespace.agents._selection import SAVED_RUN_CHANGED
from whitespace.agents.orchestrator_agent import _SYSTEM_PROMPT

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

_MAX_TOOL_CALLS = 12


@durable_execution
def handler(event: dict, context: DurableContext) -> dict:
    job_id: str = event["job_id"]
    payload: dict[str, Any] = event.get("payload", {})
    intent: str = payload.get("intent", "")
    user_id: str = payload.get("user_id", "")
    user_selected_titles: list[str] = list(payload.get("selected_titles", []))
    fresh_start: bool = bool(payload.get("fresh_start", False))

    reservation_done = False
    ownership_verified = False
    owned_expired = False
    reservation_mode: ReservationMode | None = None
    try:
        if not user_id:
            raise ReservationStateError(_USER_FACING_ERROR)

        start_outcome = run_sync_unit(
            context,
            "validate_and_start",
            lambda jid=job_id, uid=user_id: _validate_and_start(jid, uid),
        )
        ownership_verified = True
        if start_outcome == "owned_expired":
            owned_expired = True
            raise ReservationStateError(_USER_FACING_ERROR)
        reservation_mode = start_outcome

        if reservation_mode == "required":
            run_sync_unit(context, "validate_usage_config", _validate_usage_config)

        for field in ("profile_paths", "doc_paths"):
            if not owned_keys(payload.get(field, []), user_id):
                raise UploadPathError("Invalid upload path")

        combined_uploads = upload_keys(payload)
        upload_manifest: dict[str, dict[str, Any]] = {}
        if combined_uploads:
            checked = run_sync_unit(
                context,
                "check_upload_sizes",
                lambda keys=combined_uploads, uid=user_id: check_upload_sizes(keys, uid),
                floor=SLICE_FLOOR_SECONDS,
            )
            if isinstance(checked, dict):
                upload_manifest = dict(checked.get("objects", {}))

        run(open_run(user_id))
        prior: dict[str, Any] = context.step(
            lambda _: run(_rehydrate(payload)),
            name="rehydrate_session",
        )

        session: dict[str, Any] = {
            "profile": prior.get("profile"),
            "profile_paths": list(payload.get("profile_paths", [])),
            "domain": prior.get("domain", "") or payload.get("domain", ""),
            "doc_paths": list(payload.get("doc_paths", [])),
            "upload_manifest": upload_manifest,
            "keep_findings": bool(payload.get("keep_findings", False)),
            "needs": list(prior.get("needs", [])),
            "gap_run_id": prior.get("gap_run_id", ""),
            "user_selected_titles": user_selected_titles,
            "proposals": [],
            "blocked_reason": None,
        }
        gap_analysis_ran = False
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": f"## USER INTENT\n\n{intent}"},
        ]

        calls_made = 0
        turn = 0
        while calls_made < _MAX_TOOL_CALLS:
            if (
                turn == 0
                and payload.get("gap_run_id")
                and payload["gap_run_id"] != session["gap_run_id"]
            ):
                session["blocked_reason"] = SAVED_RUN_CHANGED
                break
            msgs = list(messages)
            decision: dict[str, Any] = run_unit(
                context,
                f"decide-{turn}",
                lambda _d, ms=msgs, left=_MAX_TOOL_CALLS - calls_made: _decide(
                    ms, user_selected_titles, left
                ),
                floor=SLICE_FLOOR_SECONDS,
            )
            if decision["type"] == "stop":
                if decision.get("blocked_reason"):
                    session["blocked_reason"] = decision["blocked_reason"]
                break

            calls = decision["tool_calls"]
            messages.append(
                {
                    "role": "assistant",
                    "content": decision.get("content", ""),
                    "tool_calls": calls,
                }
            )

            for k, call in enumerate(calls):
                # Older journals can include calls beyond the remaining turn budget.
                if calls_made == _MAX_TOOL_CALLS:
                    break
                calls_made += 1
                tr = dispatch_tool(
                    call,
                    session,
                    context,
                    job_id,
                    user_id,
                    fresh_start,
                    reservation_mode,
                    gap_analysis_ran,
                    turn,
                    k,
                )
                if tr.gap_ran:
                    gap_analysis_ran = True
                if tr.reservation_done:
                    reservation_done = True
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": tr.result})
            turn += 1
        else:
            session["limit_reached"] = True

        if reservation_mode == "required" and not reservation_done and user_id:
            run_sync_unit(
                context,
                "release_unused_reservation",
                lambda uid=user_id, jid=job_id: _release_reservation(uid, jid, "claimed"),
            )

        meta = _compute_final_result(session)
        published: dict[str, Any] = run_sync_unit(
            context,
            "publish_results",
            lambda: publish_and_bound(job_id, user_id, session, meta, _publish),
        )
        return published

    except ReservationStateError as rse:
        handle_reservation_error(
            context,
            job_id,
            user_id,
            rse,
            ownership_verified=ownership_verified,
            owned_expired=owned_expired,
            reservation_mode=reservation_mode,
            reservation_done=reservation_done,
        )
        raise

    except Exception as exc:
        handle_failure(
            context,
            job_id,
            user_id,
            exc,
            ownership_verified=ownership_verified,
            reservation_mode=reservation_mode,
            reservation_done=reservation_done,
        )
        raise

    finally:
        finish_run()
