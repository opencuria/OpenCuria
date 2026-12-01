"""Hydrate authorized workspace media against one conversation-wide budget."""

from __future__ import annotations

import base64
import json
from dataclasses import replace
from typing import Any

from apps.harness.access.base import RunnerAccessorError, WorkspaceAccessor
from apps.harness.providers.base import LLMMessage
from apps.harness.redaction import redact_arguments, redact_text, redact_value

from .budget import (
    AuthorizeRead,
    MediaLimitError,
    MediaLoader,
    RequestPlan,
    checked_content,
)
from .formats import (
    DATA_URL_RE,
    SUPPORTED_IMAGE_MIMES,
    content_blocks,
    part_blocks,
)
from .image_preview import MAX_IMAGE_SOURCE_BYTES, image_path_notice, prepare_image
from .limits import (
    MAX_CLAUDE_IMAGE_BASE64_CHARS,
    MAX_CLAUDE_TOOL_ARGUMENT_BYTES,
    MAX_USER_IMAGE_BLOCKS,
)
from .references import media_references


def mcp_content_blocks(content: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Preserve checked text/image ordering when returning managed MCP results."""
    canonical = []
    for item in content:
        if item.get("type") == "inputText":
            canonical.append({"type": "text", "text": item["text"]})
        elif item.get("type") == "inputImage":
            canonical.append(
                {"type": "image_url", "image_url": {"url": item["imageUrl"]}}
            )
        else:
            canonical.append(item)
    blocks = content_blocks(canonical)
    checked_content(blocks)
    result = []
    for block in blocks:
        if block["type"] == "text":
            result.append(block)
        elif block["type"] == "image":
            result.append(
                {
                    "type": "image",
                    "mimeType": block["source"]["media_type"],
                    "data": block["source"]["data"],
                    "_meta": {"codex/imageDetail": "original"},
                }
            )
        else:
            raise ValueError("Inline MCP results support text and images")
    return result or [{"type": "text", "text": ""}]


def _tool_call_text(call: dict[str, Any]) -> str:
    """Serialize a historical tool call with redacted, bounded arguments."""
    function = call.get("function")
    function = function if isinstance(function, dict) else {}
    name = str(call.get("name") or function.get("name") or "tool")
    call_id = str(call.get("id") or "")
    arguments = call.get("arguments", function.get("arguments", ""))
    if isinstance(arguments, dict):
        safe: Any = redact_arguments(arguments)
        serialized = json.dumps(safe, ensure_ascii=False, separators=(",", ":"))
    elif isinstance(arguments, str):
        try:
            parsed = json.loads(arguments)
        except (json.JSONDecodeError, TypeError):
            serialized = redact_text(arguments)
        else:
            serialized = json.dumps(
                redact_value(parsed), ensure_ascii=False, separators=(",", ":")
            )
    else:
        serialized = json.dumps(
            redact_value(arguments), ensure_ascii=False, separators=(",", ":")
        )
    raw = serialized.encode("utf-8")
    if len(raw) > MAX_CLAUDE_TOOL_ARGUMENT_BYTES:
        serialized = (
            raw[:MAX_CLAUDE_TOOL_ARGUMENT_BYTES].decode("utf-8", errors="ignore")
            + "…[tool arguments truncated]"
        )
    return (
        f"\nHistorical tool call: name={redact_text(name)} "
        f"id={redact_text(call_id)} arguments={serialized}"
    )


def _user_texts(content: str | list[dict[str, Any]] | None) -> list[str]:
    """Return user text segments, leaving structured media parts for normal mapping."""
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [
            str(part["text"])
            for part in content
            if isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
        ]
    return []


def _image_count(messages: list[LLMMessage]) -> int:
    """Count the whole request before opening or decoding any images."""
    count = 0
    for message in messages:
        if message.role == "user":
            count += sum(
                reference.kind == "image"
                for text in _user_texts(message.content)
                for reference in media_references(text)
            )
        if isinstance(message.content, list):
            count += sum(
                isinstance(part, dict) and part.get("type") == "image_url"
                for part in message.content
            )
    return count


async def _prepare_inline_images(
    content: str | list[dict[str, Any]] | None, *, paths_only: bool
) -> str | list[dict[str, Any]] | None:
    """Make historical inline images safe without reading any referenced paths."""
    if not isinstance(content, list):
        return content
    prepared: list[dict[str, Any]] = []
    for part in content:
        if not isinstance(part, dict) or part.get("type") != "image_url":
            prepared.append(part)
            continue
        label = str(part.get("path") or part.get("filename") or "image attachment")
        reason = "too many images in this request"
        if not paths_only:
            try:
                value = part.get("image_url")
                url = value.get("url") if isinstance(value, dict) else value
                match = DATA_URL_RE.fullmatch(url) if isinstance(url, str) else None
                if (
                    match is None
                    or match.group(1).lower() not in SUPPORTED_IMAGE_MIMES
                    or len(match.group(2)) > (MAX_IMAGE_SOURCE_BYTES + 2) // 3 * 4
                ):
                    raise ValueError("Unsupported or oversized image data URL")
                preview = await prepare_image(
                    base64.b64decode(match.group(2), validate=True)
                )
                encoded = base64.b64encode(preview.content).decode("ascii")
                prepared.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{preview.mime};base64,{encoded}"},
                    }
                )
                continue
            except Exception:
                # Cancellation is a BaseException and must still stop the run.
                reason = "preview unavailable; inspect the file if needed"
        prepared.append({"type": "text", "text": image_path_notice(label, reason)})
    return prepared


def _request_plan(
    prompt: str,
    history: list[LLMMessage] | None,
    *,
    include_history: bool,
    images_as_paths: bool = False,
    include_documents: bool = True,
    enforce_content_limit: bool = True,
) -> RequestPlan:
    """Preflight exact text/media inputs and the same user refs later hydrated."""
    plan = RequestPlan(
        images_as_paths=images_as_paths,
        include_documents=include_documents,
        enforce_content_limit=enforce_content_limit,
    )
    if include_history and history:
        plan.add_text("Prior conversation context:")
        for message in history:
            if message.role == "tool" and message.tool_call_id:
                prefix = f"\n\nTool result id={redact_text(message.tool_call_id)}: "
            else:
                prefix = f"\n\n{str(message.role or 'user').title()}: "
            plan.add_text(prefix)
            if message.role == "user":
                for text in _user_texts(message.content):
                    plan.add_user_text(text)
                if isinstance(message.content, list):
                    plan.add_blocks(
                        [
                            block
                            for part in message.content
                            if not (
                                isinstance(part, dict) and part.get("type") == "text"
                            )
                            for block in part_blocks(part)
                        ]
                    )
            else:
                plan.add_blocks(content_blocks(message.content))
            for call in message.tool_calls or []:
                if isinstance(call, dict):
                    plan.add_text(_tool_call_text(call))
        plan.add_text("\n\nCurrent user request: ")
    plan.add_user_text(prompt.strip())
    plan.check()
    return plan


async def _prepare_request(
    prompt: str,
    history: list[LLMMessage] | None,
    *,
    include_history: bool,
    include_documents: bool = True,
    enforce_content_limit: bool = True,
) -> tuple[RequestPlan, list[LLMMessage]]:
    """Fall back to paths before request-wide image limits can reject a run."""
    prior = list(history or [])
    messages = prior if include_history else []
    # Resumed CLI sessions already retain history: count it without replaying it.
    image_count = _image_count([*prior, LLMMessage(role="user", content=prompt)])
    paths_only = image_count > MAX_USER_IMAGE_BLOCKS
    while True:
        prepared = [
            replace(
                message,
                content=await _prepare_inline_images(
                    message.content, paths_only=paths_only
                ),
            )
            for message in messages
        ]
        try:
            plan = _request_plan(
                prompt,
                prepared,
                include_history=include_history,
                images_as_paths=paths_only,
                include_documents=include_documents,
                enforce_content_limit=enforce_content_limit,
            )
            return plan, prepared
        except MediaLimitError:
            if paths_only or not image_count:
                raise
            paths_only = True


async def _user_text_blocks(text: str, loader: MediaLoader) -> list[dict[str, Any]]:
    """Hydrate user refs in-place while retaining visible text and punctuation."""
    output: list[dict[str, Any]] = []
    cursor = 0
    for reference in media_references(text):
        if reference.kind == "document" and not loader._plan.include_documents:
            continue
        if reference.start > cursor:
            output.extend(content_blocks(text[cursor : reference.start]))
        if reference.kind == "image":
            # Retain the original path even when a preview is successfully sent.
            output.extend(content_blocks(text[reference.start : reference.end]))
            if loader._plan.images_as_paths:
                output.extend(
                    content_blocks(
                        image_path_notice(
                            reference.path, "too many images or image budget exceeded"
                        )
                    )
                )
            else:
                try:
                    output.append(await loader.load(reference.path, reference.kind))
                except Exception:
                    loader.skip(reference.path, reference.kind)
                    output.extend(
                        content_blocks(
                            image_path_notice(
                                reference.path,
                                "preview unavailable; inspect the file if needed",
                            )
                        )
                    )
            cursor = reference.end
            continue
        if not reference.markdown:
            output.extend(content_blocks(text[reference.start : reference.end]))
        try:
            output.append(await loader.load(reference.path, reference.kind))
        except MediaLimitError:
            raise
        except (FileNotFoundError, OSError, RunnerAccessorError, ValueError) as exc:
            if not reference.markdown or isinstance(exc, MediaLimitError):
                raise
            loader.skip(reference.path, reference.kind)
            output.extend(content_blocks(text[reference.start : reference.end]))
        cursor = reference.end
    if cursor < len(text):
        output.extend(content_blocks(text[cursor:]))
    return output


async def _history_message_blocks(
    message: LLMMessage, loader: MediaLoader
) -> list[dict[str, Any]]:
    """Hydrate only user-authored history; preserve other roles and results."""
    if message.role == "user":
        if isinstance(message.content, str):
            blocks = await _user_text_blocks(message.content, loader)
        elif isinstance(message.content, list):
            blocks = []
            for part in message.content:
                if isinstance(part, dict) and part.get("type") == "text":
                    text = part.get("text")
                    if isinstance(text, str):
                        blocks.extend(await _user_text_blocks(text, loader))
                        continue
                blocks.extend(part_blocks(part))
        else:
            blocks = content_blocks(message.content)
    else:
        blocks = content_blocks(message.content)
    for call in message.tool_calls or []:
        if isinstance(call, dict):
            blocks.extend(content_blocks(_tool_call_text(call)))
    return blocks


async def build_user_content(
    prompt: str,
    *,
    accessor: WorkspaceAccessor,
    history: list[LLMMessage] | None = None,
    include_history: bool = True,
    authorize_read: AuthorizeRead | None = None,
) -> str | list[dict[str, Any]]:
    """Build shared media content; unavailable images always remain as paths."""
    current_prompt = prompt.strip()
    plan, history = await _prepare_request(
        current_prompt, history, include_history=include_history
    )
    loader = MediaLoader(accessor, plan, authorize_read)
    blocks: list[dict[str, Any]] = []
    if include_history and history:
        blocks.append({"type": "text", "text": "Prior conversation context:"})
        for message in history:
            role = str(message.role or "user").title()
            if message.role == "tool" and message.tool_call_id:
                prefix = f"\n\nTool result id={redact_text(message.tool_call_id)}: "
            else:
                prefix = f"\n\n{role}: "
            blocks.append({"type": "text", "text": prefix})
            blocks.extend(await _history_message_blocks(message, loader))
        blocks.append({"type": "text", "text": "\n\nCurrent user request: "})
    blocks.extend(await _user_text_blocks(current_prompt, loader))
    return checked_content(blocks)


def _canonical_content(blocks: list[dict[str, Any]]) -> str | list[dict[str, Any]]:
    """Translate shared media blocks into the native provider content contract."""
    content: list[dict[str, Any]] = []
    for block in blocks:
        if block["type"] == "text":
            content.append(block)
        else:
            source = block["source"]
            url = f"data:{source['media_type']};base64,{source['data']}"
            if block["type"] == "image":
                content.append({"type": "image_url", "image_url": {"url": url}})
            else:
                content.append(
                    {
                        "type": "file",
                        "url": url,
                        "mime": source["media_type"],
                        "filename": block.get("title", ""),
                    }
                )
    if not any(part["type"] != "text" for part in content):
        return "".join(part["text"] for part in content)
    return content


async def hydrate_image_messages(
    messages: list[LLMMessage],
    accessor: WorkspaceAccessor,
    *,
    authorize_read: AuthorizeRead | None = None,
) -> list[LLMMessage]:
    """Apply the shared image policy without flattening native conversation roles."""
    plan, prepared = await _prepare_request(
        "",
        messages,
        include_history=True,
        include_documents=False,
        enforce_content_limit=False,
    )
    loader = MediaLoader(accessor, plan, authorize_read)
    return [
        replace(
            message,
            content=_canonical_content(await _history_message_blocks(message, loader))
            if message.role == "user"
            else message.content,
        )
        for message in prepared
    ]


def limit_image_messages(messages: list[LLMMessage]) -> list[LLMMessage]:
    """Keep subsequent tool and steering images within the same request budget."""
    images = [
        part
        for message in messages
        if isinstance(message.content, list)
        for part in message.content
        if isinstance(part, dict) and part.get("type") == "image_url"
    ]
    chars = 0
    for part in images:
        value = part.get("image_url")
        url = value.get("url") if isinstance(value, dict) else value
        if isinstance(url, str):
            chars += len(url)
    if (
        len(images) <= MAX_USER_IMAGE_BLOCKS
        and chars <= MAX_CLAUDE_IMAGE_BASE64_CHARS * 2
    ):
        return messages
    return [
        replace(
            message,
            content=[
                {
                    "type": "text",
                    "text": image_path_notice(
                        str(
                            part.get("path")
                            or part.get("filename")
                            or "referenced above"
                        ),
                        "image budget exceeded; read files individually",
                    ),
                }
                if isinstance(part, dict) and part.get("type") == "image_url"
                else part
                for part in message.content
            ],
        )
        if isinstance(message.content, list)
        else message
        for message in messages
    ]
