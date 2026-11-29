"""OpenAI Chat Completions wire format shared by OpenRouter and compatible APIs.

Mirrors OpenCode ``openai-chat.ts``: assistant tool calls replay in OpenAI
shape, finish reasons normalize to harness reasons and usage honors the
reported total.
"""

from __future__ import annotations

import json
from typing import Any

from .base import LLMMessage, Usage


def lower_tool_calls(tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replay harness tool calls as OpenAI ``function`` tool calls."""
    converted: list[dict[str, Any]] = []
    for call in tool_calls:
        if "function" in call and isinstance(call.get("function"), dict):
            converted.append(call)
            continue
        arguments = call.get("arguments", "")
        if isinstance(arguments, dict):
            arguments = json.dumps(arguments)
        converted.append(
            {
                "id": call.get("id", ""),
                "type": "function",
                "function": {
                    "name": call.get("name", ""),
                    "arguments": arguments,
                },
            }
        )
    return converted


def lower_message(message: LLMMessage) -> dict[str, Any]:
    """Lower an LLMMessage to the plain OpenAI chat wire format.

    String content passes through; list content keeps text and
    ``image_url`` parts (PNG data URLs included) verbatim.
    Tool-role messages keep ``tool_call_id``; assistant tool calls
    replay in OpenAI shape.
    """
    if message.role == "assistant" and message.tool_calls:
        data: dict[str, Any] = {"role": "assistant", "content": message.content}
        data["tool_calls"] = lower_tool_calls(message.tool_calls)
        if message.tool_call_id is not None:
            data["tool_call_id"] = message.tool_call_id
        return data
    data = {"role": message.role}
    if message.content is not None:
        data["content"] = message.content
    if message.tool_calls:
        data["tool_calls"] = list(message.tool_calls)
    if message.tool_call_id is not None:
        data["tool_call_id"] = message.tool_call_id
    return data


def map_finish_reason(finish_reason: Any) -> str | None:
    """Normalize an OpenAI-Chat finish reason.

    Returns ``None`` only when no finish reason was provided; any other raw
    value maps to a known harness reason, falling back to ``"unknown"``.
    """
    if finish_reason is None:
        return None
    if finish_reason == "stop":
        return "stop"
    if finish_reason == "length":
        return "length"
    if finish_reason in ("content_filter", "content-filter"):
        return "content_filter"
    if finish_reason in ("function_call", "tool_calls"):
        return "tool_calls"
    return "unknown"


def map_usage(raw_usage: Any, *, include_cost: bool = False) -> Usage | None:
    """Map an OpenAI-Chat usage block (honor the reported total).

    *include_cost* reads the provider-reported ``cost`` (OpenRouter).
    """
    if not isinstance(raw_usage, dict):
        return None
    prompt_tokens = int(raw_usage.get("prompt_tokens", 0) or 0)
    completion_tokens = int(raw_usage.get("completion_tokens", 0) or 0)
    reported_total = int(raw_usage.get("total_tokens", 0) or 0)
    cost = float(raw_usage.get("cost", 0.0) or 0.0) if include_cost else 0.0
    if reported_total > 0:
        total_tokens = reported_total
    elif prompt_tokens > 0 or completion_tokens > 0:
        total_tokens = prompt_tokens + completion_tokens
    else:
        total_tokens = 0
    return Usage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        cost=cost,
    )
