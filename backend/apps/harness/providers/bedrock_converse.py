"""Amazon Bedrock Converse request lowering: model IDs, messages and tools."""

from __future__ import annotations

import json
from typing import Any

from ._lowering import (
    bedrock_media_block,
    content_text,
    is_tool_error_text,
    project_openai_tool_schema,
)
from .base import ChatOptions, LLMMessage, ToolSchema

DEFAULT_REGION = "us-east-1"
DEFAULT_MAX_TOKENS = 8192

#: Cross-region inference profile prefixes (passthrough when already present).
CROSS_REGION_PREFIXES = ("global.", "us.", "eu.", "jp.", "apac.", "au.")

#: Effort → thinking budget for Anthropic Claude on Bedrock (Converse
#: ``additionalModelRequestFields.thinking``).
THINKING_BUDGET_BY_EFFORT: dict[str, int] = {
    "low": 1024,
    "medium": 4096,
    "high": 16384,
    "xhigh": 32768,
}

#: US commercial regions — prefix eligible models (not GovCloud).
_US_PREFIX_MODELS = (
    "nova-micro",
    "nova-lite",
    "nova-pro",
    "nova-premier",
    "nova-2",
    "claude",
    "deepseek.r1",
)

#: EU regions that participate in cross-region inference.
_EU_REGIONS = (
    "eu-west-1",
    "eu-west-2",
    "eu-west-3",
    "eu-north-1",
    "eu-central-1",
    "eu-south-1",
    "eu-south-2",
)

#: EU prefix-eligible model id fragments.
_EU_PREFIX_MODELS = ("claude", "nova-lite", "nova-micro", "llama3", "pixtral")

#: Tokyo/APAC prefix-eligible model id fragments.
_APAC_PREFIX_MODELS = ("claude", "nova-lite", "nova-micro", "nova-pro")

#: Australia-only Claude models.
_AU_CLAUDE_MODELS = (
    "anthropic.claude-opus-4-6",
    "anthropic.claude-sonnet-4-5",
    "anthropic.claude-haiku",
)


def resolve_bedrock_model_id(model_id: str, region: str) -> str:
    """Apply Bedrock cross-region inference profile prefixes when required.

    Mirrors OpenCode's ``amazon-bedrock`` provider matrix: passthrough ARNs
    and ids that already carry a cross-region prefix; otherwise prefix by
    region group and model family.
    """
    if model_id.startswith("arn:"):
        return model_id
    if any(model_id.startswith(prefix) for prefix in CROSS_REGION_PREFIXES):
        return model_id
    if "deepseek.v3.2" in model_id.lower() or "deepseek-v3.2" in model_id.lower():
        return model_id

    resolved_region = region or DEFAULT_REGION
    region_prefix = resolved_region.split("-")[0]

    if region_prefix == "us":
        if resolved_region.startswith("us-gov"):
            return model_id
        if any(fragment in model_id for fragment in _US_PREFIX_MODELS):
            return f"us.{model_id}"
        return model_id

    if region_prefix == "eu":
        region_ok = any(item in resolved_region for item in _EU_REGIONS)
        model_ok = any(fragment in model_id for fragment in _EU_PREFIX_MODELS)
        if region_ok and model_ok:
            return f"eu.{model_id}"
        return model_id

    if region_prefix != "ap":
        return model_id

    if resolved_region in ("ap-southeast-2", "ap-southeast-4"):
        if any(fragment in model_id for fragment in _AU_CLAUDE_MODELS):
            return f"au.{model_id}"
        return model_id

    if resolved_region in ("ap-northeast-1", "ap-northeast-2", "ap-northeast-3"):
        if any(fragment in model_id for fragment in _APAC_PREFIX_MODELS):
            return f"jp.{model_id}"
        return model_id

    if any(fragment in model_id for fragment in _APAC_PREFIX_MODELS):
        return f"apac.{model_id}"
    return model_id


def _is_anthropic_claude_model(model_id: str) -> bool:
    """Return True when *model_id* refers to an Anthropic Claude on Bedrock."""
    lowered = model_id.lower()
    return "anthropic.claude" in lowered or (
        "claude" in lowered and "anthropic" in lowered
    )


def _tool_choice_block(tool_choice: str | None) -> dict[str, Any] | None:
    """Map harness tool_choice to a Converse ``toolChoice`` block.

    Mirrors OpenCode ``bedrock-converse.ts`` ``lowerToolChoice``:
    ``auto`` → ``{"auto": {}}``, ``none`` → no toolConfig at all,
    ``required`` → ``{"any": {}}``, tool name → ``{"tool": {"name"}}``.
    ``None``/unknown defaults to ``{"auto": {}}``.
    """
    if tool_choice == "none":
        return None
    if tool_choice == "required":
        return {"any": {}}
    if tool_choice and tool_choice not in ("auto",):
        return {"tool": {"name": tool_choice}}
    return {"auto": {}}


def _user_content_blocks(
    content: str | list[dict[str, Any]] | None,
    *,
    provider: str,
) -> list[dict[str, Any]]:
    """Lower user content to Converse blocks, keeping media and text.

    Empty text blocks are filtered (Converse rejects ``{"text": ""}``).
    """
    if content is None:
        return []
    if isinstance(content, str):
        return [{"text": content}] if content else []
    blocks: list[dict[str, Any]] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        media = bedrock_media_block(part, provider=provider)
        if media is not None:
            blocks.append(media)
            continue
        if part.get("type") in ("text", "input_text", "output_text"):
            text = part.get("text")
            if isinstance(text, str) and text:
                blocks.append({"text": text})
    return blocks


def _tool_result_content(
    content: str | list[dict[str, Any]] | None,
    *,
    provider: str,
) -> list[dict[str, Any]]:
    """Lower tool output to Converse ``toolResult.content`` blocks.

    Converse ``toolResult`` blocks cannot carry ``document`` blocks
    (Bedrock API limitation, OpenCode parity: documents only ride on
    user messages). PDF/``file`` parts in tool results are therefore
    skipped (text output survives); image parts are kept, unknown media
    is dropped without crashing.
    """
    if isinstance(content, str):
        return [{"text": content}] if content else [{"text": ""}]
    blocks: list[dict[str, Any]] = []
    for part in content or []:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "file":
            # Documents are not allowed inside toolResult — skip the
            # part, keep the surrounding text (see docstring).
            continue
        media = bedrock_media_block(part, provider=provider)
        if media is not None:
            # Only image media is meaningful inside tool results;
            # a document block would be rejected there, so skip it.
            if "image" not in media:
                continue
            blocks.append(media)
            continue
        if part.get("type") in ("text", "input_text", "output_text"):
            text = part.get("text")
            if isinstance(text, str) and text:
                blocks.append({"text": text})
    if not blocks:
        text = content_text(content)
        blocks.append({"text": text})
    return blocks


def _parse_tool_arguments(raw: str) -> dict[str, Any]:
    """Parse tool-call arguments JSON, defaulting to an empty object."""
    if not raw or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _reasoning_texts(content: str | list[dict[str, Any]] | None) -> list[str]:
    """Extract reasoning content parts (no signature metadata available)."""
    if not isinstance(content, list):
        return []
    texts: list[str] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") in ("reasoning", "reasoning_content", "reasoning_text"):
            text = part.get("text")
            if isinstance(text, str) and text:
                texts.append(text)
    return texts


def _merge_message(
    messages: list[dict[str, Any]],
    role: str,
    content: list[dict[str, Any]],
) -> None:
    """Append *content* to the last message when roles match (Converse rule)."""
    if messages and messages[-1]["role"] == role:
        messages[-1]["content"].extend(content)
        return
    messages.append({"role": role, "content": content})


def build_converse_body(
    model: str,
    messages: list[LLMMessage],
    tools: list[ToolSchema],
    opts: ChatOptions,
    *,
    region: str,
    provider: str,
) -> dict[str, Any]:
    """Build the Converse Stream request body.

    Generation gap (documented): :class:`ChatOptions` only carries
    ``temperature``/``max_tokens``, so ``topP``/``stopSequences``
    (sent by OpenCode ``fromRequest``) and ``topK`` via
    ``additionalModelRequestFields.top_k`` cannot be set —
    ``additionalModelRequestFields`` only carries the Claude
    thinking config.
    """
    model_id = resolve_bedrock_model_id(model, region)
    system_blocks, converse_messages = convert_messages(messages, provider=provider)
    body: dict[str, Any] = {"modelId": model_id, "messages": converse_messages}

    if system_blocks:
        body["system"] = system_blocks

    max_tokens = opts.max_tokens or DEFAULT_MAX_TOKENS
    inference: dict[str, Any] = {"maxTokens": max_tokens}

    effort = (opts.reasoning_effort or "").strip().lower()
    additional_fields: dict[str, Any] | None = None
    if effort and _is_anthropic_claude_model(model_id):
        budget = THINKING_BUDGET_BY_EFFORT.get(
            effort, THINKING_BUDGET_BY_EFFORT["medium"]
        )
        # Claude extended thinking requires maxTokens > budget_tokens and
        # temperature unset (OpenCode transform.ts omits temperature for Claude).
        max_tokens = max(max_tokens, budget + 1)
        inference["maxTokens"] = max_tokens
        additional_fields = {
            "thinking": {"type": "enabled", "budget_tokens": budget},
        }
    elif opts.temperature is not None:
        inference["temperature"] = opts.temperature

    body["inferenceConfig"] = inference

    if additional_fields is not None:
        body["additionalModelRequestFields"] = additional_fields

    tool_choice = _tool_choice_block(opts.tool_choice)
    if tools and tool_choice is not None:
        body["toolConfig"] = {
            "tools": [
                {
                    "toolSpec": {
                        "name": tool.name,
                        "description": tool.description,
                        "inputSchema": {
                            "json": project_openai_tool_schema(tool.parameters)
                        },
                    }
                }
                for tool in tools
            ],
            "toolChoice": tool_choice,
        }

    return body


def convert_messages(
    messages: list[LLMMessage], *, provider: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split system prompts and convert harness messages to Converse form."""
    system_parts: list[str] = []
    converse_messages: list[dict[str, Any]] = []

    for message in messages:
        if message.role == "system":
            text = content_text(message.content)
            if text:
                system_parts.append(text)
            continue

        if message.role == "user":
            blocks = _user_content_blocks(message.content, provider=provider)
            if blocks:
                _merge_message(converse_messages, "user", blocks)
            continue

        if message.role == "assistant":
            # Provider order: reasoning first (Converse thinking
            # order), then assistant text, then the toolUse block(s).
            text_blocks: list[dict[str, Any]] = []
            tool_blocks: list[dict[str, Any]] = []
            reasoning_blocks: list[dict[str, Any]] = []
            text_value = content_text(message.content)
            if text_value:
                text_blocks.append({"text": text_value})
            for reasoning_text in _reasoning_texts(message.content):
                if reasoning_text:
                    reasoning_blocks.append(
                        {
                            "reasoningContent": {
                                "reasoningText": {"text": reasoning_text},
                            }
                        }
                    )
            if message.tool_calls:
                for call in message.tool_calls:
                    function = call.get("function", call)
                    if not isinstance(function, dict):
                        function = {}
                    tool_use_id = str(call.get("id", "") or "")
                    name = str(function.get("name", call.get("name", "")) or "")
                    arguments = function.get("arguments", call.get("arguments", ""))
                    tool_blocks.append(
                        {
                            "toolUse": {
                                "toolUseId": tool_use_id,
                                "name": name,
                                "input": _parse_tool_arguments(
                                    arguments
                                    if isinstance(arguments, str)
                                    else json.dumps(arguments)
                                ),
                            }
                        }
                    )
            blocks = [
                *reasoning_blocks,
                *text_blocks,
                *tool_blocks,
            ]
            if blocks:
                _merge_message(converse_messages, "assistant", blocks)
            continue

        if message.role == "tool":
            content_blocks = _tool_result_content(message.content, provider=provider)
            output_text = content_text(message.content)
            tool_use_id = str(message.tool_call_id or "")
            _merge_message(
                converse_messages,
                "user",
                [
                    {
                        "toolResult": {
                            "toolUseId": tool_use_id,
                            "content": content_blocks,
                            # LLMMessage carries no error marker; the
                            # runner writes failures as "Permission …:",
                            # "Unknown tool …" or "Tool '…' failed:"
                            # (see _lowering.is_tool_error_text).
                            "status": (
                                "error"
                                if is_tool_error_text(output_text)
                                else "success"
                            ),
                        }
                    }
                ],
            )

    system_blocks = [{"text": "\n".join(system_parts)}] if system_parts else []
    return system_blocks, converse_messages
