"""Normalize MCP ``CallToolResult`` payloads into harness tool results."""

from __future__ import annotations

import base64
import json
from typing import Any

import mcp.types as types

from apps.harness.json_types import is_object
from apps.harness.tools.base import ToolError, ToolResult

#: Hard cap for decoded MCP image bytes (never unbounded into the model).
# Fits both the 8 MiB stdio line cap and 8M-character persisted attachment cap.
MAX_MCP_IMAGE_BYTES = 5 * 1024 * 1024

#: Private result metadata the Computer Use REPL sets on every answer.
_COMPUTER_USE_META = "codex/nodeReplExecutionDurationMs"
_SUPPORTED_IMAGE_MIMES = frozenset(
    {"image/png", "image/jpeg", "image/gif", "image/webp"}
)
#: Images kept per result (the persistence cap).
_MAX_IMAGES = 2
_COMPUTER_USE_FIELDS = frozenset({"title", "code", "effect_status"})


def _is_computer_use(result: types.CallToolResult) -> bool:
    return _COMPUTER_USE_META in (result.meta or {})


class _RenderedContent:
    """Text, model content and attachments rendered from result blocks."""

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.content: list[dict[str, Any]] = []
        self.attachments: list[dict[str, str]] = []

    def add(self, block: types.ContentBlock) -> None:
        """Render one content block."""
        match block:
            case types.TextContent():
                self.texts.append(block.text or "")
                self.content.append({"type": "text", "text": block.text})
            case types.ImageContent():
                self._add_image(block)
            case types.ResourceLink():
                uri = str(block.uri or "")
                self.texts.append(f"[resource: {block.name or uri} ({uri})]")
            case types.EmbeddedResource():
                self.texts.append(_embedded_resource_text(block.resource))
            case types.AudioContent():
                self.texts.append(
                    f"[audio content ({block.mimeType or 'audio'}) not supported]"
                )

    def _add_image(self, block: types.ImageContent) -> None:
        mime = str(block.mimeType or "").lower()
        descriptor, attachment = _decode_image_block(
            mime, str(block.data or ""), len(self.attachments)
        )
        if attachment:
            self.attachments.append(attachment)
            self.content.append(
                {"type": "image_url", "image_url": {"url": attachment["url"]}}
            )
        if descriptor:
            self.texts.append(descriptor)

    def add_structured(self, structured: dict[str, Any] | None) -> None:
        """Append ``structuredContent`` as JSON unless a text block carries it."""
        if not structured:
            return
        rendered = json.dumps(structured, ensure_ascii=False, sort_keys=True)
        if not self.texts or (
            rendered
            and rendered not in "\n".join(self.texts)
            and not _serializes(self.texts, structured)
        ):
            self.texts.append(rendered)

    def output(self) -> str:
        """Return the joined, non-empty text parts."""
        return "\n".join(part for part in self.texts if part).strip()


def _error_from(result: types.CallToolResult) -> ToolError:
    """Return the tool error an ``isError`` result becomes (text blocks joined)."""
    texts = [
        block.text for block in result.content if isinstance(block, types.TextContent)
    ]
    message = "\n".join(texts).strip() or "MCP tool reported an error"
    content = (
        [{"type": "text", "text": message[:4000]}] if _is_computer_use(result) else None
    )
    return ToolError(message[:2000], tool="", content=content)


def _metadata(
    structured: dict[str, Any] | None, attachments: list[dict[str, str]]
) -> dict[str, Any]:
    """Attachments plus the bounded Computer Use summary fields, if any."""
    metadata: dict[str, Any] = {"attachments": attachments} if attachments else {}
    computer_use = (structured or {}).get("computer_use")
    if is_object(computer_use):
        metadata["computer_use"] = {
            key: value[:240]
            for key, value in computer_use.items()
            if key in _COMPUTER_USE_FIELDS and isinstance(value, str)
        }
    return metadata


def normalize_call_result(result: types.CallToolResult) -> ToolResult:
    """Normalize an MCP ``CallToolResult`` into a harness ``ToolResult``.

    - ``isError`` -> :class:`ToolError` (existing tool-error path).
    - ``TextContent`` blocks are joined; ``structuredContent`` is appended
      as JSON when no text exists (or supplements it).
    - ``ResourceLink``/``EmbeddedResource`` become readable descriptors.
    - Bounded image blocks become tool attachments for the model and
      persisted chat.
    """
    if result.isError:
        raise _error_from(result)
    rendered = _RenderedContent()
    for block in result.content:
        rendered.add(block)
    rendered.add_structured(result.structuredContent)
    computer_use = _is_computer_use(result)
    output = rendered.output()
    if not output and not computer_use:
        output = "[MCP tool returned no text output]"
    return ToolResult(
        output=output,
        metadata=_metadata(result.structuredContent, rendered.attachments),
        attachments=rendered.attachments,
        content=rendered.content if computer_use else None,
    )


def _serializes(texts: list[str], structured: dict[str, Any]) -> bool:
    """Whether a text block already is *structured* as JSON (MCP spec advice)."""
    for text in texts:
        try:
            if json.loads(text) == structured:
                return True
        except ValueError:
            continue
    return False


def _image_rejection(mime: str, data: str, attachment_count: int) -> str | None:
    """Return why an image block is not decoded, or None to decode it."""
    if ("image/jpeg" if mime == "image/jpg" else mime) not in _SUPPORTED_IMAGE_MIMES:
        return f"[image ({mime or 'unknown'}) not supported]"
    if not data:
        return "[empty image content]"
    if len(data) > (MAX_MCP_IMAGE_BYTES * 4) // 3 + 16:
        return f"[image ({mime}) exceeds {MAX_MCP_IMAGE_BYTES} byte limit]"
    if attachment_count >= _MAX_IMAGES:
        return f"[additional image ({mime}) omitted]"
    return None


def _decode_image_block(
    mime: str, data: str, attachment_count: int
) -> tuple[str, dict[str, str] | None]:
    """Decode a bounded image into a model-visible attachment.

    Keep at most two images (the persistence cap). Restrict MIME to
    formats accepted by our image provider path;
    never send untrusted/unsupported MIME data URLs to a provider.
    """
    rejection = _image_rejection(mime, data, attachment_count)
    if rejection is not None:
        return rejection, None
    normalized_mime = "image/jpeg" if mime == "image/jpg" else mime
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:  # binascii.Error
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


def _embedded_resource_text(
    resource: types.TextResourceContents | types.BlobResourceContents,
) -> str:
    """Render an embedded resource as a short text descriptor."""
    uri = str(resource.uri or "")
    mime = str(resource.mimeType or "")
    if isinstance(resource, types.TextResourceContents) and resource.text.strip():
        snippet = resource.text.strip()
        if len(snippet) > 4000:
            snippet = snippet[:4000] + "…"
        prefix = (
            f"[embedded resource {uri} ({mime})]"
            if uri or mime
            else "[embedded resource]"
        )
        return f"{prefix}\n{snippet}"
    size_note = ""
    if isinstance(resource, types.BlobResourceContents) and resource.blob:
        # Never str() the whole payload: it is already a base64 string
        # in memory — its length alone sizes the descriptor.
        size_note = f" ({len(resource.blob)} chars)"
    label = uri or mime or "resource"
    return f"[embedded resource: {label}{size_note}]"
