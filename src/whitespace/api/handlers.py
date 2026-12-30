"""Job handlers registered on the local queue in BYOK mode."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from whitespace.api._request_inputs import StagedInputs, bind_request

if TYPE_CHECKING:
    from whitespace.orchestration.pipeline import Pipeline
    from whitespace.queue.local_queue import LocalAsyncQueue

logger = logging.getLogger(__name__)

KEYS_NOT_SAVED = "Your new keys could not be saved. Enter them again."


def _blocked(reason: str) -> dict[str, Any]:
    return {
        "status": "blocked",
        "reason": reason,
        "needs": [],
        "proposals": [],
        "questions": [],
        "stage": "",
    }


def _unbound_upload(payload: dict[str, Any]) -> bool:
    from whitespace.api.state import app_state

    return (
        app_state.ingest_job_id is not None
        and payload.get("ingest_job_id") is None
        and not payload.get("selected_titles")
        and not payload.get("question_answers")
        and not payload.get("gap_run_id")
    )


def _upload_refusal(payload: dict[str, Any]) -> str | None:
    from whitespace.api.state import app_state

    upload = payload.get("ingest_job_id")
    if upload is not None and upload != app_state.ingest_job_id:
        return "These uploads have been replaced. Upload the documents again."
    if _unbound_upload(payload) and (
        not app_state.is_ingest_consumed() or payload.get("fresh_start")
    ):
        return "Specify the upload job to analyse. Upload the documents again."
    return None


def register_handlers(queue: LocalAsyncQueue) -> None:
    from whitespace.api._pipeline_start import CredentialsNotSet
    from whitespace.api.state import app_state

    async def handle_ingest(job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        profile_paths: list[str] = payload.get("profile_paths", [])
        domain_paths: list[str] = payload.get("domain_paths", [])

        app_state.ingest_job_id = job_id
        if profile_paths:
            app_state.clear_profile()
            app_state.set_profile_paths(profile_paths)

        all_paths = app_state.get_profile_paths() + domain_paths
        domain = ", ".join(payload.get("domain_keywords", []))
        app_state.set_pending_ingest(
            domain,
            all_paths,
            bool(payload.get("keep_findings", False)),
        )
        return {"documents_staged": len(all_paths)}

    async def handle_orchestrate(job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if reason := _upload_refusal(payload):
            return _blocked(reason)
        if app_state.credentials_error() is not None:
            return _blocked(KEYS_NOT_SAVED)
        try:
            async with app_state.use_pipeline() as pipeline:
                return await _run_orchestrator(job_id, payload, pipeline)
        except CredentialsNotSet as exc:
            raise RuntimeError(str(exc)) from exc

    queue.register_handler("ingest", handle_ingest)
    queue.register_handler("orchestrate", handle_orchestrate)


async def _run_orchestrator(
    job_id: str, payload: dict[str, Any], pipeline: Pipeline
) -> dict[str, Any]:
    from whitespace.agents._orchestrator_actions import OrchestratorActions
    from whitespace.agents.orchestrator_agent import OrchestratorAgent
    from whitespace.api.state import app_state

    if reason := _upload_refusal(payload):
        return _blocked(reason)
    staged = StagedInputs.capture(app_state, query_only=_unbound_upload(payload))
    store = app_state.get_store()
    gap_run = await store.get_latest_gap_run() if store is not None else None
    session = bind_request(job_id, payload, staged, gap_run)
    if isinstance(session, str):
        return _blocked(session)
    result = await OrchestratorAgent(pipeline.router).run(
        payload.get("intent", ""),
        OrchestratorActions(
            pipeline,
            session,
            state_writer=app_state if session.ingest_generation is not None else None,
        ),
    )
    if session.pending_stage == "gap":
        app_state.record_paused_ingest(session.analysed_generation)
    elif session.gap_analysis_ran and not session.pending_questions:
        if session.answers_applied:
            app_state.mark_paused_ingest_consumed(session.gap_run_id)
        elif session.analysed_generation is not None:
            app_state.mark_ingest_consumed(session.analysed_generation, job_id)
    identity = {"gap_run_id": session.gap_run_id} if result.status == "awaiting_selection" else {}
    return {
        **identity,
        "needs": [n.model_dump() for n in result.needs],
        "proposals": [p.model_dump() for p in result.proposals],
        "status": result.status,
        "reason": result.reason,
        "questions": [
            {
                "question_id": q.question_id,
                "question": q.question,
                "hypothesis": q.hypothesis,
                "rationale": q.rationale,
            }
            for q in result.questions
        ],
        "stage": result.stage,
    }
