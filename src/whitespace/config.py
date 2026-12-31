import os
from typing import Literal

from pydantic import PositiveInt, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _env_files() -> tuple[str, ...]:
    creds = os.environ.get("CREDS_ENV_FILE", "")
    if creds:
        return (".env", creds)
    return (".env",)


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_file=_env_files(), extra="ignore")

    # Operating mode
    mode: Literal["byok", "saas"] = "byok"

    # Neo4j
    neo4j_uri: str = ""
    neo4j_username: str = ""
    neo4j_password: str = ""
    neo4j_database: str = ""
    aura_instanceid: str = ""
    aura_instancename: str = ""

    # BYOK (OpenRouter: single key, access to all providers)
    openrouter_api_key: str = ""

    # Search API keys (BYOK or server-side)
    exa_api_key: str = ""
    firecrawl_api_key: str = ""

    # Graphiti
    graphiti_namespace: str = "default"
    graphiti_model: str = "openai/gpt-4o-mini"
    # Placeholder models for low-cost testing. The final allocation is not decided.
    graphiti_bedrock_model: str = "amazon.nova-micro-v1:0"
    graphiti_bedrock_small_model: str = "amazon.nova-micro-v1:0"
    graphiti_embedding_model: str = "cohere.embed-english-v3"
    graphiti_rerank_model: str = "cohere.rerank-v3-5:0"
    graphiti_bedrock_max_tokens: int = 8192
    # Graph build: 0 adds one item at a time; above 0, groups of that size in one bulk add.
    graph_build_bulk_size: int = 0
    graph_item_seconds: float = 600.0
    # Explanations of entity groups in one council run, in total and for one member. Provisional.
    community_description_limit: PositiveInt = 12
    community_description_limit_per_role: PositiveInt = 4

    # SaaS-only: Clerk auth
    clerk_issuer: str = ""
    clerk_jwks_url: str = ""

    # SaaS-only: AWS resources
    sqs_queue_url: str = ""
    dynamodb_jobs_table: str = "whitespace-jobs"
    dynamodb_usage_table: str = "whitespace-usage"
    sessions_table: str = ""
    aws_region: str = "us-east-1"

    # Session store (BYOK: SQLite)
    sqlite_db_path: str = "data/whitespace.db"

    # Paused question runs (BYOK: LangGraph checkpoints)
    question_checkpoint_db_path: str = "data/question_checkpoints.db"

    # Gap-run snapshots (BYOK only; empty disables them)
    gap_snapshot_dir: str = ""

    # Observability
    langsmith_api_key: str = ""
    langsmith_project: str = ""
    langsmith_tracing: bool = False
    langsmith_endpoint: str = "https://api.smith.langchain.com"
    langsmith_consent_tier: Literal["full", "anonymised", "metadata_only"] = "full"

    @model_validator(mode="after")
    def _description_share_fits(self) -> "Config":
        if self.community_description_limit_per_role > self.community_description_limit:
            raise ValueError(
                "community_description_limit_per_role "
                f"({self.community_description_limit_per_role}) must not be above "
                f"community_description_limit ({self.community_description_limit})"
            )
        return self

    @model_validator(mode="after")
    def _derive_aura_uri(self) -> "Config":
        if self.neo4j_uri == "" and self.aura_instanceid != "" and self.aura_instancename != "":
            self.neo4j_uri = f"neo4j+s://{self.aura_instanceid}.databases.neo4j.io"
        return self
