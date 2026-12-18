"""Compact model decisions for replay, with exact lookup of confirmed gap titles."""

from __future__ import annotations

import json
import logging
from typing import Any

from _runtime import get_pipeline

from whitespace.agents._orchestrator_tool_defs import TOOL_DEFINITIONS
from whitespace.agents._selection import requested_titles

logger = logging.getLogger(__name__)

_MAX_DECISION_BYTES = 32_000
_PARAMETERS = {tool["name"]: tool["parameters"]["properties"] for tool in TOOL_DEFINITIONS}


def selection_ids(titles: list[str]) -> dict[str, str]:
    """Number the confirmed titles in request order, avoiding literal title collisions."""
    unique = dict.fromkeys(titles)
    result = {}
    index = 0
    for title in unique:
        index += 1
        while f"gap-{index}" in unique:
            index += 1
        result[f"gap-{index}"] = title
    return result


def _compact_call(call: dict[str, Any], ids: dict[str, str]) -> dict[str, Any]:
    name = call["name"]
    supplied = call.get("arguments") or {}
    if not isinstance(supplied, dict):
        supplied = {}
    args = {key: supplied[key] for key in _PARAMETERS.get(name, {}) if key in supplied}
    if name == "run_ideation":
        requested = requested_titles(args)
        args = {
            "selected_titles": [
                key for key, title in ids.items() if key in requested or title in requested
            ]
        }
    return {"id": call["id"], "name": name, "arguments": args}


async def _decide(
    messages: list[dict[str, Any]], selected: list[str], remaining: int
) -> dict[str, Any]:
    """Journal only executable calls. Never truncate a tool argument into a different request."""
    response = await get_pipeline().router.call(
        role="orchestrator", messages=messages, temperature=0.2, tools=TOOL_DEFINITIONS
    )
    calls = response.get("tool_calls") or []
    content = response.get("content") or ""
    decision: dict[str, Any] = {"type": "stop", "content": content[:1024]}
    if calls:
        ids = selection_ids(selected)
        decision.update(
            type="tool_call",
            tool_calls=[_compact_call(call, ids) for call in calls[:remaining]],
        )
    if len(json.dumps(decision, ensure_ascii=True)) > _MAX_DECISION_BYTES:
        decision["content"] = ""
        if len(json.dumps(decision, ensure_ascii=True)) > _MAX_DECISION_BYTES:
            decision = {
                "type": "stop",
                "content": "",
                "blocked_reason": "Request exceeds the decision size limit. Shorten your input.",
            }
    retained = len(decision["content"])
    if retained < len(content):
        logger.warning("Decision content retained %d of %d characters", retained, len(content))
    return decision
