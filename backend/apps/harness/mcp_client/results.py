"""Normalize MCP ``CallToolResult`` payloads into harness tool results."""

from __future__ import annotations

import json
from typing import Any

import mcp.types as types

from ..tools.base import ToolError, ToolResult

#: Hard cap for decoded MCP image bytes (never unbounded into the model).
# Fits both the 8 MiB stdio line cap and 8M-character persisted attachment cap.
MAX_MCP_IMAGE_BYTES = 5 * 1024 * 1024


def normalize_call_result(result: types.CallToolResult) -> ToolResult:
    """Normalize an MCP ``CallToolResult`` into a harness ``ToolResult``.

    - ``isError`` -> :class:`ToolError` (existing tool-error path).
    - ``TextContent`` blocks are joined; ``structuredContent`` is appended
      as JSON when no text exists (or supplements it).
    - ``ResourceLink``/``EmbeddedResource`` become readable descriptors.
    - Bounded image blocks become tool attachments for the model and
      persisted chat.
    """
    if getattr(result, "isError", False):
        texts = [
            block.text
            for block in (result.content or [])
            if getattr(block, "type", "") == "text"
        ]
        message = "\n".join(texts).strip() or "MCP tool reported an error"
        private_meta = getattr(result, "meta", None) or {}
        content = (
            [{"type": "text", "text": message[:4000]}]
            if "codex/nodeReplExecutionDurationMs" in private_meta
            else None
        )
        raise ToolError(message[:2000], tool="", content=content)
    texts: list[str] = []
    attachments: list[dict[str, str]] = []
    content: list[dict[str, Any]] = []
    for block in result.content or []:
        block_type = getattr(block, "type", "")
        if block_type == "text":
            texts.append(getattr(block, "text", "") or "")
            content.append({"type": "text", "text": block.text})
        elif block_type == "image":
            mime = str(getattr(block, "mimeType", "") or "").lower()
            data = str(getattr(block, "data", "") or "")
            descriptor, attachment = _decode_image_block(mime, data, len(attachments))
            if attachment:
                attachments.append(attachment)
                content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": attachment["url"]},
                    }
                )
            if descriptor:
                texts.append(descriptor)
        elif block_type == "resource_link":
            uri = str(getattr(block, "uri", "") or "")
            name = str(getattr(block, "name", "") or uri)
            texts.append(f"[resource: {name} ({uri})]")
        elif block_type == "resource":
            resource = getattr(block, "resource", None)
            texts.append(_embedded_resource_text(resource))
        elif block_type == "audio":
            mime = str(getattr(block, "mimeType", "") or "audio")
            texts.append(f"[audio content ({mime}) not supported]")
        else:  # pragma: no cover - forward-compatible
            texts.append(f"[unsupported MCP content: {block_type}]")
    structured = getattr(result, "structuredContent", None)
    if structured:
        try:
            rendered = json.dumps(structured, ensure_ascii=False, sort_keys=True)
        except Exception:  # pragma: no cover - defensive
            rendered = str(structured)
        if not texts:
            texts.append(rendered)
        elif (
            rendered
            and rendered not in "\n".join(texts)
            and not _serializes(texts, structured)
        ):
            texts.append(rendered)
    output = "\n".join(part for part in texts if part).strip()
    private_meta = getattr(result, "meta", None) or {}
    is_computer_use = "codex/nodeReplExecutionDurationMs" in private_meta
    if not output and not is_computer_use:
        output = "[MCP tool returned no text output]"
    metadata = {"attachments": attachments} if attachments else {}
    computer_use = (
        structured.get("computer_use") if isinstance(structured, dict) else None
    )
    if isinstance(computer_use, dict):
        metadata["computer_use"] = {
            key: value[:240]
            for key, value in computer_use.items()
            if key in {"title", "code", "effect_status"} and isinstance(value, str)
        }
    return ToolResult(
        output=output,
        metadata=metadata,
        attachments=attachments,
        content=content if is_computer_use else None,
    )


def _serializes(texts: list[str], structured: Any) -> bool:
    """Whether a text block already is *structured* as JSON (MCP spec advice)."""
    for text in texts:
        try:
            if json.loads(text) == structured:
                return True
        except ValueError:
            continue
    return False


def _decode_image_block(
    mime: str, data: str, attachment_count: int
) -> tuple[str, dict[str, str] | None]:
    """Decode a bounded image into a model-visible attachment.

    Keep at most two images (the persistence cap). Restrict MIME to
    formats accepted by our image provider path;
    never send untrusted/unsupported MIME data URLs to a provider.
    """
    import base64 as _base64

    supported = {"image/png", "image/jpeg", "image/gif", "image/webp"}
    normalized_mime = "image/jpeg" if mime == "image/jpg" else mime
    if normalized_mime not in supported:
        return f"[image ({mime or 'unknown'}) not supported]", None
    if not data:
        return "[empty image content]", None
    if len(data) > (MAX_MCP_IMAGE_BYTES * 4) // 3 + 16:
        return f"[image ({mime}) exceeds {MAX_MCP_IMAGE_BYTES} byte limit]", None
    if attachment_count >= 2:
        return f"[additional image ({mime}) omitted]", None
    try:
        raw = _base64.b64decode(data, validate=True)
    except Exception:
        return f"[image ({mime}) with undecodable data]", None
    if len(raw) > MAX_MCP_IMAGE_BYTES:
        return (
            (
                f"[image ({mime}, {len(raw)} bytes) exceeds "
                f"{MAX_MCP_IMAGE_BYTES} byte limit]"
            ),
            None,
        )
    attachment = {
        "type": "file",
        "mime": normalized_mime,
        "url": f"data:{normalized_mime};base64,{data}",
        "filename": "",
    }
    return "", attachment


def _embedded_resource_text(resource: Any) -> str:
    """Render an embedded resource as a short text descriptor."""
    if resource is None:
        return "[embedded resource]"
    uri = str(getattr(resource, "uri", "") or "")
    mime = str(getattr(resource, "mimeType", "") or "")
    text = getattr(resource, "text", None)
    if isinstance(text, str) and text.strip():
        snippet = text.strip()
        if len(snippet) > 4000:
            snippet = snippet[:4000] + "…"
        prefix = (
            f"[embedded resource {uri} ({mime})]"
            if uri or mime
            else "[embedded resource]"
        )
        return f"{prefix}\n{snippet}"
    blob = getattr(resource, "blob", None)
    size_note = ""
    if isinstance(blob, str) and blob:
        # Never str() the whole payload: it is already a base64 string
        # in memory — its length alone sizes the descriptor.
        size_note = f" ({len(blob)} chars)"
    label = uri or mime or "resource"
    return f"[embedded resource: {label}{size_note}]"
