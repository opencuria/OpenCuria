"""Claude SDK message parsing and normalized stream-event helpers."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from claude_agent_sdk import (
    ResultMessage,
    StreamEvent,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)
from claude_agent_sdk.types import ContentBlock

from apps.harness.contracts.steering import SteerEntry
from apps.harness.providers.base import Usage


def _native_media(value: object) -> list[tuple[str, str]]:
    """Return ``(mime, base64)`` media of a native tool result.

    Covers Read's ``tool_response`` (``{"type": "image"|"pdf", "file": ...}``)
    and SDK tool-result content blocks with a base64 source.
    """
    if isinstance(value, dict):
        file = value.get("file")
        if not isinstance(file, dict) or value.get("type") not in {"image", "pdf"}:
            return []
        data = file.get("base64")
        if not isinstance(data, str) or not data:
            return []
        mime = "application/pdf" if value["type"] == "pdf" else file.get("type")
        return [(str(mime or ""), data)]
    media: list[tuple[str, str]] = []
    for block in value if isinstance(value, list) else []:
        if not isinstance(block, dict):
            continue
        source = block.get("source")
        if (
            block.get("type") in {"image", "document"}
            and isinstance(source, dict)
            and source.get("type") == "base64"
            and isinstance(source.get("data"), str)
        ):
            media.append((str(source.get("media_type") or ""), source["data"]))
    return media


def _media_output(media: list[tuple[str, str]]) -> str:
    """Summarize media-only native results like OpenCuria's Read tool."""
    if all(mime == "application/pdf" for mime, _ in media):
        return "PDF read successfully"
    return "Image read successfully"


@dataclass
class StepState:
    """Streaming state for API-message steps in one root or delegated scope."""

    step: int = 0
    started: bool = False
    #: Partial stream events arrive for this scope, so each of its tool calls
    #: reaches the projector as a ``tool_use`` block before the call executes.
    streams_partials: bool = False
    active_calls: set[str] = field(default_factory=set)
    awaiting_next_step: bool = False
    streamed: dict[tuple[str, int, str], str] = field(default_factory=dict)
    current_message_id: str = ""
    block_types: dict[tuple[str, int], str] = field(default_factory=dict)
    block_order: dict[str, list[tuple[int, str]]] = field(default_factory=dict)
    completed_blocks: set[tuple[str, int, str]] = field(default_factory=set)
    completed_messages: set[str] = field(default_factory=set)
    usage_by_message: dict[str, Usage] = field(default_factory=dict)
    finished_usage: Usage = field(default_factory=Usage)
    text: list[str] = field(default_factory=list)
    reasoning: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class QueuedCall:
    """A native tool call the stream projected before its hook arrived."""

    #: Registry tool of the call.
    tool: str
    step: int
    #: Parent Task/Agent call of a subagent's call ("" at the root).
    parent: str


@dataclass(eq=False)
class SentMessage:
    """A message of the user that the model of a running turn may not have yet."""

    entry: SteerEntry
    #: What the CLI calls it; empty while it is not with the CLI.
    uuid: str = ""


#: Hook ``agent_type`` of the agents an ultracode Workflow run spawns.
WORKFLOW_AGENT_TYPE = "workflow-subagent"


@dataclass
class WorkflowRun:
    """A root Workflow call OpenCuria authorized and the agents it admitted.

    One call fans out to many background agents; each agent is projected as
    its own subtask keyed by its agent id, so child transcripts never mix.
    """

    label: str
    task_id: str = ""
    agents: list[str] = field(default_factory=list)


_BLOCK_TYPES: dict[type[object], str] = {
    TextBlock: "text",
    ThinkingBlock: "thinking",
    ToolUseBlock: "tool_use",
    ToolResultBlock: "tool_result",
}
#: Fields of a native tool result that carry its output, by priority.
_OUTPUT_FIELDS = ("content", "stdout", "output", "result", "message")


def _json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _item_texts(items: list[object], *, text_only: bool = False) -> str:
    """Join the ``text`` of dict items (only ``type: text`` ones if asked)."""
    return "\n".join(
        str(item.get("text", ""))
        for item in items
        if isinstance(item, dict) and (not text_only or item.get("type") == "text")
    )


def _mapping_output(value: dict[Any, Any]) -> str:
    """Return the text of a dict tool result (media summary, output field, JSON)."""
    media = _native_media(value)
    if media:
        return _media_output(media)
    key = next((key for key in _OUTPUT_FIELDS if key in value), None)
    if key is None:
        return _json_text(value)
    nested = value[key]
    if isinstance(nested, list):
        return _item_texts(nested)
    if isinstance(nested, dict):
        return _json_text(nested)
    return str(nested or "")


def _list_output(value: list[object]) -> str:
    """Return the text blocks of a list tool result, else its media summary."""
    text = _item_texts(value, text_only=True)
    if text:
        return text
    media = _native_media(value)
    return _media_output(media) if media else ""


def _block_texts(content: list[object]) -> str:
    """Join the text of SDK content blocks (dicts or block objects)."""
    texts: list[str] = []
    for item in content:
        if isinstance(item, dict):
            if item.get("text") is not None:
                texts.append(str(item.get("text", "")))
        elif getattr(item, "text", None) is not None:
            texts.append(str(getattr(item, "text", "")))
    return "\n".join(texts)


def _model_usage_tokens(model_usage: object) -> tuple[int, int]:
    """Sum input (incl. cache) and output tokens over ``modelUsage`` entries.

    The SDK does not validate the CLI's JSON, so entries are checked here.
    """
    if not isinstance(model_usage, dict):
        return 0, 0
    entries = [value for value in model_usage.values() if isinstance(value, dict)]
    input_tokens = sum(
        int(value.get("inputTokens", 0) or 0)
        + int(value.get("cacheReadInputTokens", 0) or 0)
        + int(value.get("cacheCreationInputTokens", 0) or 0)
        for value in entries
    )
    output_tokens = sum(int(value.get("outputTokens", 0) or 0) for value in entries)
    return input_tokens, output_tokens


class ClaudeEventNormalizer:
    """Stateless conversion from Claude SDK payloads to harness primitives."""

    @classmethod
    def stream_usage(cls, message: StreamEvent) -> tuple[str, Usage] | None:
        """Read an API message usage snapshot from stream boundaries."""
        raw = message.event
        if raw.get("type") == "message_start":
            api_message = raw.get("message")
            usage = api_message.get("usage") if isinstance(api_message, dict) else None
            message_id = (
                str(api_message.get("id") or "")
                if isinstance(api_message, dict)
                else ""
            )
        elif raw.get("type") == "message_delta":
            usage = raw.get("usage")
            message_id = ""
        else:
            return None
        mapped = cls.message_usage(usage)
        return (message_id, mapped) if mapped is not None else None

    @staticmethod
    def message_usage(raw: object) -> Usage | None:
        """Map one API message's token usage, including cache token fields."""
        if not isinstance(raw, dict):
            return None

        def count(key: str) -> int:
            try:
                return int(raw.get(key) or 0)
            except (TypeError, ValueError):
                return 0

        prompt = (
            count("input_tokens")
            + count("cache_read_input_tokens")
            + count("cache_creation_input_tokens")
        )
        completion = count("output_tokens")
        if not any(
            key in raw
            for key in (
                "input_tokens",
                "cache_read_input_tokens",
                "cache_creation_input_tokens",
                "output_tokens",
            )
        ):
            return None
        return Usage(
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=prompt + completion,
        )

    @staticmethod
    def stream_block_start(message: StreamEvent) -> tuple[int, str, str, str] | None:
        """Return content-block index, type, tool name and tool-use ID."""
        raw = message.event
        if raw.get("type") != "content_block_start":
            return None
        try:
            index = int(raw.get("index", 0))
        except (TypeError, ValueError):
            index = 0
        block = raw.get("content_block")
        block = block if isinstance(block, dict) else {}
        return (
            index,
            str(block.get("type") or ""),
            str(block.get("name") or ""),
            str(block.get("id") or ""),
        )

    @staticmethod
    def stream_block_stop(message: StreamEvent) -> int | None:
        """Return the index of a completed content block, if present."""
        raw = message.event
        if raw.get("type") != "content_block_stop":
            return None
        try:
            return int(raw.get("index", 0))
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def partial_delta(message: StreamEvent) -> tuple[int, str, str, str] | None:
        """Return index, slot, field and text for a content delta."""
        raw = message.event
        if raw.get("type") != "content_block_delta":
            return None
        delta = raw.get("delta")
        if not isinstance(delta, dict):
            return None
        kind = str(delta.get("type") or "")
        if kind == "text_delta":
            text, slot, field_name = str(delta.get("text") or ""), "text", "text"
        elif kind == "thinking_delta":
            text, slot, field_name = (
                str(delta.get("thinking") or ""),
                "thinking",
                "reasoning",
            )
        else:
            return None
        try:
            index = int(raw.get("index", 0))
        except (TypeError, ValueError):
            index = 0
        return index, slot, field_name, text

    @staticmethod
    def user_tool_results(message: UserMessage) -> list[tuple[str, Any, bool]]:
        """Extract only tool-result blocks from SDK user messages."""
        if not isinstance(message.content, list):
            return []
        return [
            (block.tool_use_id, block.content, bool(block.is_error))
            for block in message.content
            if isinstance(block, ToolResultBlock) and block.tool_use_id
        ]

    @staticmethod
    def block_type(block: ContentBlock) -> str:
        """Return a content-block discriminator for a parsed SDK block."""
        return _BLOCK_TYPES.get(type(block), "")

    @staticmethod
    def content_text(block: ContentBlock) -> str:
        """Read text or thinking content from a parsed SDK block."""
        if isinstance(block, TextBlock):
            return block.text
        return block.thinking if isinstance(block, ThinkingBlock) else ""

    @staticmethod
    def tool_attachments(value: object) -> list[dict[str, Any]]:
        """Map native image/PDF tool results to data-URL attachments."""
        return [
            {"type": "file", "mime": mime, "url": f"data:{mime};base64,{data}"}
            for mime, data in _native_media(value)
        ]

    @staticmethod
    def tool_output(value: object) -> str:
        """Normalize SDK-native tool results into bounded readable text."""
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, dict):
            return _mapping_output(value)
        if isinstance(value, list):
            return _list_output(value)
        content = getattr(value, "content", None)
        if isinstance(content, list):
            return _block_texts(content)
        return str(value)

    @staticmethod
    def result_usage(result: ResultMessage) -> Usage:
        """Map one SDK result's per-run tokens and reported cost to the common type."""
        cost = result.total_cost_usd
        model_usage = result.model_usage
        # ``usage`` covers this run only. ``modelUsage`` is restored by the CLI on
        # ``--resume`` and spans the whole conversation, so summing it would count
        # earlier turns again and inflate the last step_finish (the context size).
        per_run = ClaudeEventNormalizer.message_usage(result.usage)
        if per_run is not None:
            return Usage(
                prompt_tokens=per_run.prompt_tokens,
                completion_tokens=per_run.completion_tokens,
                total_tokens=per_run.total_tokens,
                cost=float(cost or 0.0),
            )
        input_tokens, output_tokens = _model_usage_tokens(model_usage)
        return Usage(
            prompt_tokens=input_tokens,
            completion_tokens=output_tokens,
            total_tokens=input_tokens + output_tokens,
            cost=float(cost or 0.0),
        )


__all__ = ["ClaudeEventNormalizer", "StepState"]
