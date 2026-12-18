import logging

from fastapi import APIRouter, Depends, HTTPException, Request

from whitespace.api.models import JobResponse, OrchestrateRequest
from whitespace.domain import JobStatus
from whitespace.middleware.auth import CurrentUser, get_current_user
from whitespace.middleware.usage import check_usage
from whitespace.queue.base import JobQueue

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/orchestrate", response_model=JobResponse)
async def trigger_orchestration(
    body: OrchestrateRequest,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    _usage: None = Depends(check_usage),
) -> JobResponse:
    """Submit a natural-language intent; the orchestrator decides what to run."""
    if body.selected_titles and (not body.gap_run_id or body.fresh_start):
        raise HTTPException(422, "Select gaps from a saved run before starting ideation.")
    if body.gap_run_id and (
        body.ingest_job_id
        or body.question_answers
        or not (body.selected_titles or body.fresh_start)
    ):
        raise HTTPException(422, "Submit the saved run separately from other inputs.")
    logger.info("Orchestration requested by user=%s", user.user_id)
    queue: JobQueue = request.app.state.queue
    job_id = await queue.enqueue(
        "orchestrate",
        {
            "intent": body.intent,
            "ingest_job_id": body.ingest_job_id,
            "gap_run_id": body.gap_run_id,
            "selected_titles": body.selected_titles,
            "fresh_start": body.fresh_start,
            **body.model_dump(include={"keep_findings"}, exclude_unset=True),
            "question_answers": (
                None
                if body.question_answers is None
                else [a.model_dump() for a in body.question_answers]
            ),
            "ask_questions": body.ask_questions,
        },
    )
    return JobResponse(job_id=job_id, status=JobStatus.PENDING)
