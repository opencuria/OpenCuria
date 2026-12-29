"""One conversation-wide media budget and its metered, authorized loader."""

from __future__ import annotations

import base64
import os
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.access.file_types import FileContent
from apps.harness.json_types import is_object

from .formats import (
    SUPPORTED_IMAGE_MIMES,
    document_block,
    image_block,
    sniff_attachment_mime,
)
from .image_preview import MAX_IMAGE_SOURCE_BYTES, prepare_image
from .limits import (
    MAX_CLAUDE_DOCUMENT_BYTES,
    MAX_CLAUDE_IMAGE_BASE64_CHARS,
    MAX_USER_CONTENT_BYTES,
    MAX_USER_IMAGE_BLOCKS,
    MAX_USER_MEDIA_BLOCKS,
)
from .references import media_references, workspace_media_path

AuthorizeRead = Callable[[str], Awaitable[bool]]
MediaKey = tuple[str, str]


class MediaAuthorizationError(RuntimeError):
    """Raised when a user-referenced media file is not authorized for reading."""


def ask_once(authorize_read: AuthorizeRead | None) -> AuthorizeRead | None:
    """Remember what the user answered per path, for one message.

    Its content may be built more than once, with a loader each.
    """
    if authorize_read is None:
        return None
    answers: dict[str, bool] = {}

    async def remembered(path: str) -> bool:
        if path not in answers:
            answers[path] = await authorize_read(path)
        return answers[path]

    return remembered


async def read_media_no_follow(
    accessor: WorkspaceAccessor, path: str, *, max_size: int
) -> FileContent:
    """Read media without following symlinks, never falling back to normal reads."""
    return await accessor.read_file_no_follow(path, max_size=max_size)


def _text(value: object) -> str | None:
    """Return *value* when it is a string."""
    return value if isinstance(value, str) else None


class MediaLimitError(ValueError):
    """Raised when user media exceeds a bounded Claude request limit."""


@dataclass
class RequestPlan:
    """Single preflight accounting for text, inline media, and user references."""

    references: Counter[MediaKey] = field(default_factory=Counter[MediaKey])
    text_bytes: int = 0
    media_chars: int = 0
    image_bytes: int = 0
    document_bytes: int = 0
    image_count: int = 0
    media_count: int = 0
    images_as_paths: bool = False
    include_documents: bool = True
    enforce_content_limit: bool = True

    def add_text(self, text: str) -> None:
        """Account for UTF-8 text in the shared request budget."""
        self.text_bytes += len(text.encode("utf-8"))

    def add_blocks(self, blocks: list[dict[str, Any]]) -> None:
        """Validate and account for already-inline text, images and documents."""
        for block in blocks:
            kind = block.get("type")
            if kind == "text":
                self.add_text(str(block.get("text") or ""))
                continue
            source = block.get("source")
            if not is_object(source):
                raise ValueError("Claude media block has no valid source")
            mime, encoded = _text(source.get("media_type")), _text(source.get("data"))
            if mime is None or encoded is None:
                raise ValueError("Claude media block has no valid base64 source")
            if kind == "image":
                checked = image_block(mime, encoded)
                self.image_count += 1
                self.image_bytes += len(
                    base64.b64decode(checked["source"]["data"], validate=True)
                )
            elif kind == "document":
                checked = document_block(mime, encoded, str(block.get("title") or ""))
                self.document_bytes += len(
                    base64.b64decode(checked["source"]["data"], validate=True)
                )
            else:
                raise ValueError(
                    f"Unsupported Claude content block: {kind or 'unknown'}"
                )
            self.media_count += 1
            self.media_chars += len(encoded)

    def add_user_text(self, text: str) -> None:
        """Account for text and media references without opening any files."""
        self.add_text(text)
        for reference in media_references(text):
            if reference.kind == "image" and self.images_as_paths:
                continue
            if reference.kind == "document" and not self.include_documents:
                continue
            self.references[(reference.path, reference.kind)] += 1

    def check(self) -> None:
        """Reject impossible requests before reading any workspace media."""
        images = self.image_count + sum(
            count for (_path, kind), count in self.references.items() if kind == "image"
        )
        media = self.media_count + sum(self.references.values())
        if images > MAX_USER_IMAGE_BLOCKS:
            raise MediaLimitError("Claude request has too many image blocks")
        if media > MAX_USER_MEDIA_BLOCKS:
            raise MediaLimitError("Claude request has too many media blocks")
        if self.image_bytes > MAX_CLAUDE_IMAGE_BASE64_CHARS * 3 // 2:
            raise MediaLimitError("Claude aggregate image limit exceeded")
        if self.document_bytes > MAX_CLAUDE_DOCUMENT_BYTES:
            raise MediaLimitError("Claude aggregate PDF limit exceeded")
        if (
            self.enforce_content_limit
            and self.text_bytes + self.media_chars > MAX_USER_CONTENT_BYTES
        ):
            raise MediaLimitError("Claude request content exceeds the input limit")


def checked_content(blocks: list[dict[str, Any]]) -> str | list[dict[str, Any]]:
    """Validate the complete serialized request and simplify text-only input."""
    plan = RequestPlan()
    plan.add_blocks(blocks)
    plan.check()
    if not plan.media_count:
        return "".join(str(block.get("text") or "") for block in blocks)
    return blocks


class MediaLoader:
    """Authorize, cache, and meter user media reads against one preflight plan."""

    def __init__(
        self,
        accessor: WorkspaceAccessor,
        plan: RequestPlan,
        authorize_read: AuthorizeRead | None,
    ) -> None:
        """Bind no-follow reads and per-path authorization to a preflight plan."""
        self._accessor = accessor
        self._plan = plan
        self._authorize_read = authorize_read
        self._loaded: dict[MediaKey, tuple[FileContent, str]] = {}
        self._failed: dict[MediaKey, Exception] = {}
        self._authorized: set[str] = set()
        self._remaining = plan.references.copy()
        self._file_chars = 0
        self._file_image_bytes = 0
        self._file_pdf_bytes = 0

    def _read_limit(self, key: MediaKey) -> int:
        """Return a raw-byte cap accounting for every repeated emitted block."""
        _path, kind = key
        uses = self._remaining[key]
        available_chars = (
            MAX_USER_CONTENT_BYTES
            - self._plan.text_bytes
            - self._plan.media_chars
            - self._file_chars
        )
        limit = min(
            available_chars * 3 // (4 * uses),
            MAX_CLAUDE_IMAGE_BASE64_CHARS * 3 // 4
            if kind == "image"
            else MAX_CLAUDE_DOCUMENT_BYTES,
        )
        if kind == "image":
            limit = min(
                limit,
                (
                    MAX_CLAUDE_IMAGE_BASE64_CHARS * 3 // 2
                    - self._plan.image_bytes
                    - self._file_image_bytes
                )
                // uses,
            )
        else:
            limit = min(
                limit,
                (
                    MAX_CLAUDE_DOCUMENT_BYTES
                    - self._plan.document_bytes
                    - self._file_pdf_bytes
                )
                // uses,
            )
        if limit <= 0:
            raise MediaLimitError("Claude aggregate media limit exceeded")
        return limit

    @property
    def plan(self) -> RequestPlan:
        """Return the preflight plan this loader meters against."""
        return self._plan

    async def load(self, path: str, kind: str) -> dict[str, Any]:
        """Return one validated media block, reading/authorizing a path once."""
        safe_path = workspace_media_path(path)
        if safe_path is None:
            raise ValueError("User media reference must stay inside /workspace")
        key = (safe_path, kind)
        if self._remaining[key] <= 0:
            raise ValueError("Unexpected media reference after request preflight")
        if key in self._failed:
            raise self._failed[key]
        if key not in self._loaded:
            try:
                self._loaded[key] = await self._read(key)
            except Exception as exc:
                self._failed[key] = exc
                raise
        stored, mime = self._loaded[key]
        if kind == "image" and len(stored.content) > self._read_limit(key):
            raise MediaLimitError("Image preview exceeds the remaining request budget")
        encoded = base64.b64encode(stored.content).decode("ascii")
        block = (
            image_block(mime, encoded)
            if kind == "image"
            else document_block(mime, encoded, os.path.basename(safe_path))
        )
        self._remaining[key] -= 1
        self._file_chars += len(encoded)
        if kind == "image":
            self._file_image_bytes += len(stored.content)
        else:
            self._file_pdf_bytes += len(stored.content)
        return block

    async def _authorize(self, safe_path: str) -> None:
        """Ask once per path whether the user may have it read."""
        if safe_path in self._authorized or self._authorize_read is None:
            return
        if not await self._authorize_read(safe_path):
            raise MediaAuthorizationError(
                f"Access to user-referenced media was denied: {safe_path}"
            )
        self._authorized.add(safe_path)

    async def _read(self, key: MediaKey) -> tuple[FileContent, str]:
        """Read, type-check and (for images) preview one media file."""
        safe_path, kind = key
        await self._authorize(safe_path)
        limit = MAX_IMAGE_SOURCE_BYTES if kind == "image" else self._read_limit(key)
        stored = await read_media_no_follow(
            self._accessor,
            safe_path,
            max_size=limit if kind == "image" else limit + 1,
        )
        if stored.truncated or stored.size > limit or len(stored.content) > limit:
            raise MediaLimitError(f"Workspace {kind} exceeds Claude's input limit")
        mime = sniff_attachment_mime(stored.content[:4096], safe_path, stored.mime)
        allowed = SUPPORTED_IMAGE_MIMES if kind == "image" else {"application/pdf"}
        if mime not in allowed:
            raise ValueError(f"Unsupported Claude workspace media type: {mime}")
        if kind != "image":
            return stored, mime
        preview = await prepare_image(stored.content)
        return FileContent(content=preview.content, mime=preview.mime), preview.mime

    def skip(self, path: str, kind: str) -> None:
        """Release one preflight reference that a missing Markdown image skipped."""
        key = (path, kind)
        if self._remaining[key] > 0:
            self._remaining[key] -= 1
