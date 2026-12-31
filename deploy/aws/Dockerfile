FROM python:3.11-slim AS builder

WORKDIR /app

COPY pyproject.toml .
COPY src/ src/

RUN pip install --no-cache-dir ".[saas]"
RUN pip install --no-cache-dir \
    "aws-durable-execution-sdk-python>=1.3,<2" \
    "awslambdaric>=4,<5" \
    "urllib3==2.8.1"

FROM python:3.11-slim

WORKDIR /app

COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

COPY src/ src/
COPY model_registry.yaml .
COPY deploy/aws/lambda/pipeline_orchestrator/handler.py \
     deploy/aws/lambda/pipeline_orchestrator/_actions.py \
     deploy/aws/lambda/pipeline_orchestrator/_artifacts.py \
     deploy/aws/lambda/pipeline_orchestrator/_job_state.py \
     deploy/aws/lambda/pipeline_orchestrator/_community_step.py \
     deploy/aws/lambda/pipeline_orchestrator/_gap_identify_actions.py \
     deploy/aws/lambda/pipeline_orchestrator/_reservation_state.py \
     deploy/aws/lambda/pipeline_orchestrator/_gap_step.py \
     deploy/aws/lambda/pipeline_orchestrator/_ideation_step.py \
     deploy/aws/lambda/pipeline_orchestrator/_ideation_progress.py \
     deploy/aws/lambda/pipeline_orchestrator/_ideation_retrieval_step.py \
     deploy/aws/lambda/pipeline_orchestrator/_gap_actions.py \
     deploy/aws/lambda/pipeline_orchestrator/_budget.py \
     deploy/aws/lambda/pipeline_orchestrator/_deadline.py \
     deploy/aws/lambda/pipeline_orchestrator/_http_abort.py \
     deploy/aws/lambda/pipeline_orchestrator/_socket_cleanup.py \
     deploy/aws/lambda/pipeline_orchestrator/_stage_state.py \
     deploy/aws/lambda/pipeline_orchestrator/_reservation_ops.py \
     deploy/aws/lambda/pipeline_orchestrator/_dispatch.py \
     deploy/aws/lambda/pipeline_orchestrator/_connection.py \
     deploy/aws/lambda/pipeline_orchestrator/_failure.py \
     deploy/aws/lambda/pipeline_orchestrator/_runtime.py \
     deploy/aws/lambda/pipeline_orchestrator/_session_store.py \
     deploy/aws/lambda/pipeline_orchestrator/_settings.py \
     deploy/aws/lambda/pipeline_orchestrator/_teardown.py \
     deploy/aws/lambda/pipeline_orchestrator/_upload_transfer.py \
     deploy/aws/lambda/pipeline_orchestrator/_uploads.py \
     deploy/aws/lambda/pipeline_orchestrator/_loop.py \
     deploy/aws/lambda/pipeline_orchestrator/_decisions.py ./

ENV MODE=saas
ENV MODEL_REGISTRY_PATH=/app/model_registry.yaml

ENTRYPOINT ["python", "-m", "awslambdaric"]
CMD ["handler.handler"]
