"""Provider client factory: Bedrock (SaaS) or OpenRouter (BYOK)."""

from __future__ import annotations

import logging
from typing import Any

from openai import (
    APIConnectionError,
    APITimeoutError,
    AsyncOpenAI,
    RateLimitError,
)

from whitespace.config import Config
from whitespace.models.bedrock_provider import call_bedrock
from whitespace.models.dispatch_guard import DispatchGuard
from whitespace.models.openrouter_provider import call_openrouter
from whitespace.models.registry import ModelEntry

logger = logging.getLogger(__name__)

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

_OPENROUTER_MODEL_MAP: dict[str, str] = {
    "anthropic.claude-opus-4-6-v1": "anthropic/claude-opus-4.6",
    "anthropic.claude-opus-4-8": "anthropic/claude-opus-4.8",
    "anthropic.claude-sonnet-4-6": "anthropic/claude-sonnet-4.6",
    "openai.gpt-5.4": "openai/gpt-5.4",
    "deepseek.v3.2": "deepseek/deepseek-v3.2",
    "zai.glm-5": "z-ai/glm-5",
    # OpenRouter no longer has kimi-k2-thinking, and kimi-k2.5 ends there on 26 January 2027.
    "moonshot.kimi-k2-thinking": "moonshotai/kimi-k2.6",
    "mistral.mistral-large-3-675b-instruct": "mistralai/mistral-large-2512",
    "amazon.nova-micro-v1:0": "amazon/nova-micro-v1",
    "amazon.nova-2-lite-v1:0": "amazon/nova-2-lite-v1",
    "amazon.nova-pro-v1:0": "amazon/nova-pro-v1",
}

_BEDROCK_PROFILE_ONLY: frozenset[str] = frozenset(
    {
        "anthropic.claude-opus-4-6-v1",
        "anthropic.claude-opus-4-8",
        "anthropic.claude-sonnet-4-6",
        "openai.gpt-5.4",
        "amazon.nova-2-lite-v1:0",
    }
)

TRANSIENT_EXCEPTIONS: tuple[type[Exception], ...] = (
    APITimeoutError,
    APIConnectionError,
    RateLimitError,
    TimeoutError,
    ConnectionError,
)


class ProviderFactory:
    """Constructs provider-specific LLM clients from Config."""

    def __init__(self, config: Config) -> None:
        self._config = config
        self._openrouter_client: AsyncOpenAI | None = None
        self._bedrock_client: object | None = None

    def _get_openrouter_client(self) -> AsyncOpenAI:
        if self._openrouter_client is None:
            self._openrouter_client = AsyncOpenAI(
                base_url=OPENROUTER_BASE_URL,
                api_key=self._config.openrouter_api_key,
                max_retries=0,
            )
        return self._openrouter_client

    def _get_bedrock_client(self) -> Any:
        if self._bedrock_client is None:
            import boto3
            from botocore.config import Config as BotoConfig

            self._bedrock_client = boto3.client(
                "bedrock-runtime",
                region_name=self._config.aws_region,
                config=BotoConfig(retries={"total_max_attempts": 1}),
            )
        return self._bedrock_client

    def _resolve_openrouter_model(self, entry: ModelEntry) -> str:
        mapped = _OPENROUTER_MODEL_MAP.get(entry.model_id)
        if mapped is not None:
            return mapped
        return f"{entry.provider}/{entry.model_id}"

    def _resolve_bedrock_model(self, entry: ModelEntry) -> str:
        """Return the ``us.`` inference profile ID for a model that Bedrock serves only
        through a profile, and the registry ID for every other model."""
        if entry.model_id in _BEDROCK_PROFILE_ONLY:
            return f"us.{entry.model_id}"
        return entry.model_id

    async def call(
        self,
        entry: ModelEntry,
        messages: list[dict[str, Any]],
        temperature: float,
        response_format: dict[str, Any] | None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        *,
        guard: DispatchGuard | None = None,
    ) -> dict[str, Any]:
        if self._config.mode == "saas":
            return await call_bedrock(
                self._get_bedrock_client(),
                self._resolve_bedrock_model(entry),
                entry,
                messages,
                temperature,
                response_format,
                tools,
                tool_choice,
                guard=guard,
            )
        return await call_openrouter(
            self._get_openrouter_client(),
            self._resolve_openrouter_model(entry),
            entry,
            messages,
            temperature,
            response_format,
            tools,
            tool_choice,
            guard=guard,
        )
