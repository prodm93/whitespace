"""How much each configured model can read in one request, and how much a request can need."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from whitespace.models.openrouter_provider import to_openai_messages, to_openai_tools

# What a provider adds itself: its instructions for tools and the marks around each message.
_PROVIDER_TOKENS = 2_000


@dataclass(frozen=True, slots=True)
class Window:
    """The tokens of a request and its answer together, and the part kept for the answer."""

    tokens: int
    answer: int


# The smallest window that OpenRouter's model list and the Amazon Bedrock model cards gave
# for each model on 2026-12-22. Update an entry together with the model registry.
WINDOWS: dict[str, Window] = {
    "anthropic.claude-opus-4-6-v1": Window(1_000_000, 128_000),
    "anthropic.claude-opus-4-8": Window(1_000_000, 128_000),
    "anthropic.claude-sonnet-4-6": Window(1_000_000, 128_000),
    "openai.gpt-5.4": Window(1_050_000, 128_000),
    "deepseek.v3.2": Window(131_072, 16_000),
    "zai.glm-5": Window(198_000, 16_000),
    "moonshot.kimi-k2-thinking": Window(256_000, 16_000),
    "mistral.mistral-large-3-675b-instruct": Window(256_000, 16_000),
    "amazon.nova-micro-v1:0": Window(128_000, 10_000),
    "amazon.nova-2-lite-v1:0": Window(1_000_000, 64_000),
    "amazon.nova-pro-v1:0": Window(300_000, 10_000),
}
_SMALLEST = min(WINDOWS.values(), key=lambda window: window.tokens - window.answer)


def most_tokens(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> int:
    """The most tokens that the messages and the tools can be for any model.

    A token is at least one byte of text, so the bytes of the request are never fewer.
    """
    sent = [to_openai_messages(messages), to_openai_tools(tools or [])]
    text = json.dumps(sent, ensure_ascii=False)
    return len(text.encode("utf-8", "surrogatepass")) + _PROVIDER_TOKENS


def takes(model_id: str, tokens: int) -> bool:
    """Whether the model can read ``tokens`` and still has room to answer.

    A model without an entry gets the smallest known window.
    """
    window = WINDOWS.get(model_id, _SMALLEST)
    return tokens <= window.tokens - window.answer
