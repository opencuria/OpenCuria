"""Translate checked shared media; PDFs use isolated bounded text extraction."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import structlog

from apps.harness.access.base import WorkspaceAccessor, sanitize_harness_path
from apps.harness.access.file_types import guess_mime_type
from apps.harness.access.guest import guest_of
from apps.harness.contracts.engine import RunOptions
from apps.harness.media.budget import ask_once, read_media_no_follow
from apps.harness.media.context import build_user_content, name_history_documents
from apps.harness.media.formats import content_blocks, data_url_block
from apps.harness.media.limits import MAX_CLAUDE_DOCUMENT_BYTES, MAX_USER_CONTENT_BYTES
from apps.harness.providers.base import LLMMessage
from apps.harness.tools.skill import deliver_message_skills

log = structlog.get_logger(__name__)

PDF_TIMEOUT = 10
MAX_PDF_TEXT_BYTES = 512 * 1024
#: Characters a message may have together with the documents of the chat before it.
#: Codex refuses more than a million, and the context of many models holds fewer.
_MAX_TOLD = 600_000
_PDF_WORKER = Path(__file__).resolve().parents[1] / "shared" / "pdf_worker.py"


def _pdf_record_text(output: bytes) -> str:
    """Return the text of the PDF worker's bounded JSON result."""
    if len(output) > MAX_PDF_TEXT_BYTES * 6 + 1024:
        raise ValueError("PDF extraction exceeded its output limit")
    record = json.loads(output)
    if "error" in record:
        raise ValueError(record["error"])
    text = record["text"]
    if not isinstance(text, str) or len(text.encode()) > MAX_PDF_TEXT_BYTES:
        raise ValueError("Extracted PDF exceeds the text limit")
    return "PDF extracted text only (images and layout are not preserved):\n" + text


async def _reap(process: asyncio.subprocess.Process) -> None:
    """Kill and reap *process*, even while the caller is being cancelled."""
    # wait_for cancels communicate, not the child. Always kill and reap it,
    # including on caller cancellation; never leave a parser thread running.
    if process.returncode is None:
        # The process may exit between the status check and kill.
        with contextlib.suppress(ProcessLookupError):
            process.kill()
    reaped = asyncio.create_task(process.wait())
    cancelled = False
    while not reaped.done():
        try:
            await asyncio.shield(reaped)
        except asyncio.CancelledError:
            cancelled = True
    reaped.result()
    if cancelled:
        raise asyncio.CancelledError


async def _pdf_text(block: dict[str, Any]) -> str:
    """Extract PDF text in a cancellable process with hard CPU/memory limits."""
    source = block["source"]
    data_url_block(f"data:{source['media_type']};base64,{source['data']}")
    payload = base64.b64decode(source["data"], validate=True)
    if len(payload) > MAX_CLAUDE_DOCUMENT_BYTES:
        raise ValueError("PDF exceeds the input limit")
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(_PDF_WORKER),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={"LANG": "C.UTF-8"},
    )
    try:
        try:
            output, _ = await asyncio.wait_for(
                process.communicate(payload), PDF_TIMEOUT
            )
        except TimeoutError:
            raise ValueError("PDF extraction exceeded its time limit") from None
        if process.returncode:
            raise ValueError("PDF extraction exceeded resource limits or failed")
        return _pdf_record_text(output)
    finally:
        await _reap(process)


async def convert(
    blocks: list[dict[str, Any]], *, dynamic: bool = False
) -> list[dict[str, Any]]:
    """Convert checked blocks to Codex input with aggregate request bounds."""
    output: list[dict[str, Any]] = []
    total = 0
    for block in blocks:
        kind = block["type"]
        if kind == "document":
            text = await _pdf_text(block)
            total += len(text.encode())
            output.append({"type": "inputText" if dynamic else "text", "text": text})
        elif kind == "text":
            total += len(block["text"].encode())
            output.append(
                {"type": "inputText" if dynamic else "text", "text": block["text"]}
            )
        elif kind == "image":
            source = block["source"]
            url = f"data:{source['media_type']};base64,{source['data']}"
            data_url_block(url)
            total += len(url.encode())
            output.append(
                {
                    "type": "inputImage" if dynamic else "image",
                    "imageUrl" if dynamic else "url": url,
                }
            )
        else:
            raise ValueError("Unsupported Codex content block")
        if total > MAX_USER_CONTENT_BYTES:
            raise ValueError("Codex request content exceeds the input limit")
    return output


async def user_input(
    prompt: str,
    *,
    accessor: WorkspaceAccessor,
    opts: RunOptions,
    include_history: bool,
) -> list[dict[str, Any]]:
    """Hydrate only authorized no-follow workspace media before conversion.

    ``opts`` describes this message: its skills and the history before it. The
    documents of the history are only named if one has no text, or all too much.
    """
    context = await deliver_message_skills(accessor, opts.message_skills)
    authorize_read = ask_once(opts.authorize_file_read)

    async def build(history: list[LLMMessage]) -> list[dict[str, Any]]:
        content = await build_user_content(
            LLMMessage(role="user", content=prompt, skill_context=context),
            accessor=accessor,
            history=history,
            include_history=include_history,
            authorize_read=authorize_read,
        )
        return await convert(
            content_blocks(content) if isinstance(content, str) else content
        )

    if not (include_history and opts.history):
        return await build(opts.history)
    with contextlib.suppress(ValueError):
        told = await build(opts.history)
        if sum(len(part.get("text", "")) for part in told) <= _MAX_TOLD:
            return told
    return await build(name_history_documents(opts.history))


async def dynamic_content(
    content: str | list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Convert inline tool results without fetching arbitrary file or HTTP URLs."""
    return await convert(content_blocks(content), dynamic=True)


_PREVIEW_MIME_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
_MAX_PREVIEW_BYTES = 6_000_000


def _inline_image(item: dict[str, Any]) -> list[dict[str, Any]]:
    """Return a generated image's inline base64 result as an attachment."""
    encoded = item.get("result")
    if not isinstance(encoded, str) or not encoded or len(encoded) > 8_000_000:
        return []
    url = encoded if encoded.startswith("data:") else "data:image/png;base64," + encoded
    try:
        block = data_url_block(url)
    except ValueError:
        return []
    if block.get("type") != "image":
        return []
    return [
        {
            "type": "file",
            "mime": block["source"]["media_type"],
            "url": url,
            "filename": "generated.png",
        }
    ]


async def _workspace_image(
    raw_path: str,
    accessor: WorkspaceAccessor,
    authorize_read: Callable[[str], Awaitable[bool]],
) -> list[dict[str, Any]]:
    """Read one authorized workspace image as an attachment."""
    path = sanitize_harness_path(raw_path, guest_of(accessor))
    if not path.startswith("/workspace/") or not await authorize_read(path):
        return []
    stored = await read_media_no_follow(accessor, path, max_size=_MAX_PREVIEW_BYTES)
    mime = guess_mime_type(path)
    if (
        stored.truncated
        or len(stored.content) > _MAX_PREVIEW_BYTES
        or mime not in _PREVIEW_MIME_TYPES
    ):
        return []
    return [
        {
            "type": "file",
            "mime": mime,
            "filename": path.rsplit("/", 1)[-1],
            "url": f"data:{mime};base64," + base64.b64encode(stored.content).decode(),
        }
    ]


async def image_attachments(
    item: dict[str, Any],
    *,
    accessor: WorkspaceAccessor | None,
    authorize_read: Callable[[str], Awaitable[bool]],
) -> list[dict[str, Any]]:
    """Hydrate only bounded, authorized no-follow workspace images."""
    if item.get("type") not in {"imageGeneration", "imageView"}:
        return []
    raw_path = item.get("savedPath") or item.get("path")
    if not raw_path:
        return _inline_image(item)
    if not accessor:
        return []
    try:
        return await _workspace_image(str(raw_path), accessor, authorize_read)
    except Exception:
        # A missing preview must not fail an already executed tool.
        log.info("codex_image_preview_unavailable", exc_info=True, secret_safe=True)
        return []
