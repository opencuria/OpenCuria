"""Bounded file-transfer framing and upload reassembly, independent of Socket.IO.

Reads above ``CHUNK_B64_SIZE`` travel as ordered base64 chunk events plus a
metadata-only result; smaller replies carry content inline. Harness writes
always use start/chunk/finish, with zero chunks for empty files.

The control adapter validates file destinations and invokes the file manager.
This component owns only encoded buffers, transfer identity, limits and expiry;
it never reads or writes workspace files or imports workspace orchestration.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Literal

from typing_extensions import NotRequired, TypedDict

from src.generated import realtime_runner as protocol

#: Base64 characters per chunk event (realtime contract), a multiple of 4 so
#: concatenated chunks stay valid without re-padding.
CHUNK_B64_SIZE = protocol.FILE_CHUNK_B64_SIZE

#: Upper bound for the number of chunks per ``harness:write_file_*`` transfer
#: (realtime contract): about 12 MiB of raw bytes, which covers the write cap
#: with headroom.
MAX_UPLOAD_CHUNKS_PER_TRANSFER = protocol.FILE_UPLOAD_MAX_CHUNKS


class ReadMetadata(TypedDict):
    """Fields every chunk and the result of one harness read repeat."""

    workspace_id: str
    request_id: str
    path: str
    size: NotRequired[int]
    truncated: NotRequired[bool]
    mime_type: NotRequired[str]


def normalize_base64(payload: str) -> str:
    """Return *payload* with all whitespace removed."""
    if not payload:
        return ""
    # The native splitter shares regex \s's Unicode whitespace rules without
    # invoking the regex engine on every file-transfer chunk.
    return "".join(payload.split())


def split_base64_chunks(payload: str, size: int = CHUNK_B64_SIZE) -> list[str]:
    """Split whitespace-free base64 into chunks of at most *size* chars.

    The chunk size is rounded down to a multiple of 4 so every non-final
    chunk stays valid base64 on its own and chunks can be concatenated
    without re-padding.
    """
    if size <= 0:
        raise ValueError("chunk size must be positive")
    size -= size % 4
    clean = normalize_base64(payload)
    if not clean:
        return []
    return [clean[i : i + size] for i in range(0, len(clean), size)]


def should_chunk(payload: str, limit: int = CHUNK_B64_SIZE) -> bool:
    """Return True when *payload* is too large for a single inline result."""
    return len(normalize_base64(payload)) > limit


def max_b64_chars_for_raw_bytes(raw_bytes: int) -> int:
    """Return the base64 char budget for *raw_bytes* of raw data (+ slack)."""
    return (raw_bytes + 2) // 3 * 4 + 4


UploadKind = Literal["harness-write"]


@dataclass(frozen=True)
class UploadTarget:
    """Validated destination and file options retained until upload completion."""

    workspace_id: str
    path: str
    mode: int = 0o644


@dataclass(frozen=True)
class UploadChunk:
    """One announced chunk of an upload (its JSON types checked on arrival)."""

    workspace_id: str
    path: str
    index: int
    total_chunks: int
    content: str


@dataclass
class _PendingUpload:
    target: UploadTarget
    total_chunks: int
    max_size: int
    created_at: float
    chunks: dict[int, str] = field(default_factory=dict[int, str])
    buffered_chars: int = 0


class UploadTransfers:
    """Own pending chunked harness writes (browsers upload over HTTP)."""

    def __init__(self) -> None:
        """Create an empty connection-scoped upload buffer."""
        self._uploads: dict[tuple[UploadKind, str], _PendingUpload] = {}

    @staticmethod
    def parse_total_chunks(total: int) -> int:
        """Bound a start announcement by the upload chunk cap."""
        if total < 0 or total > MAX_UPLOAD_CHUNKS_PER_TRANSFER:
            raise ValueError("invalid total_chunks for transfer")
        return total

    def prune(self) -> None:
        """Drop buffers created more than 120 seconds ago, without refreshing TTL."""
        now = time.monotonic()
        expired = [
            key
            for key, upload in self._uploads.items()
            if now - upload.created_at > 120.0
        ]
        for key in expired:
            self._uploads.pop(key, None)

    def start(
        self,
        kind: UploadKind,
        request_id: str,
        *,
        target: UploadTarget,
        total_chunks: int,
        max_size: int,
    ) -> None:
        """Reserve a validated transfer in the shared 16-upload buffer budget.

        The repeated start of an unfinished transfer begins it anew.
        """
        key = (kind, request_id)
        self._uploads.pop(key, None)
        if len(self._uploads) >= 16:
            raise ValueError("too many concurrent uploads")
        self._uploads[key] = _PendingUpload(
            target=target,
            total_chunks=total_chunks,
            max_size=max_size,
            created_at=time.monotonic(),
        )

    def pending(self, kind: UploadKind, request_id: str) -> bool:
        """Whether the transfer was started and is not finished."""
        return (kind, request_id) in self._uploads

    def append(self, kind: UploadKind, request_id: str, chunk: UploadChunk) -> None:
        """Validate and buffer one chunk; callers discard on protocol errors."""
        upload = self._uploads.get((kind, request_id))
        if upload is None:
            raise ValueError("unknown upload transfer")
        self._check_target(upload, chunk.workspace_id, chunk.path, label="upload")
        index_n = self._chunk_index(upload, chunk)
        clean = normalize_base64(chunk.content)
        if not clean:
            raise ValueError(f"empty chunk {index_n}")
        if len(clean) > CHUNK_B64_SIZE:
            raise ValueError(f"chunk {index_n} too large")
        if upload.buffered_chars + len(clean) > max_b64_chars_for_raw_bytes(
            upload.max_size
        ):
            self.discard(kind, request_id)
            raise ValueError(f"Upload exceeds maximum size of {upload.max_size} bytes")
        upload.chunks[index_n] = clean
        upload.buffered_chars += len(clean)

    def finish(
        self,
        kind: UploadKind,
        request_id: str,
        *,
        workspace_id: str,
        path: str,
        announced: int | None,
    ) -> tuple[UploadTarget, str] | None:
        """Consume an upload, preserving namespace-specific wire errors.

        Returns None if parts of it got lost on the way.
        """
        key = (kind, request_id)
        upload = self._uploads.get(key)
        label = "write"
        if upload is None:
            raise ValueError(f"unknown {label} transfer")
        self._check_target(upload, workspace_id, path, label=label)
        if announced is not None and announced != upload.total_chunks:
            raise ValueError(f"total_chunks mismatch for {label}")
        self._uploads.pop(key)
        # Indices are unique and in range.
        if len(upload.chunks) != upload.total_chunks:
            return None
        parts = (upload.chunks[index] for index in range(upload.total_chunks))
        return upload.target, "".join(parts)

    @staticmethod
    def _chunk_index(upload: _PendingUpload, chunk: UploadChunk) -> int:
        """Return the chunk's index once it is new and within the transfer."""
        index_n, total_n = chunk.index, chunk.total_chunks
        if total_n != upload.total_chunks:
            raise ValueError("total_chunks mismatch for upload")
        if index_n < 0 or index_n >= total_n:
            raise ValueError("chunk index out of range")
        if index_n in upload.chunks:
            raise ValueError(f"duplicate chunk {index_n}")
        return index_n

    @staticmethod
    def _check_target(
        upload: _PendingUpload, workspace_id: str, path: str, *, label: str
    ) -> None:
        if upload.target.workspace_id != workspace_id:
            raise ValueError(f"workspace mismatch for {label}")
        if upload.target.path != path:
            raise ValueError(f"path mismatch for {label}")

    def discard(self, kind: UploadKind, request_id: str) -> None:
        """Drop one transfer after a malformed request or execution failure."""
        self._uploads.pop((kind, request_id), None)

    def cancel(self, kind: UploadKind, request_id: str, workspace_id: object) -> bool:
        """Drop a transfer; False if it belongs to another workspace."""
        upload = self._uploads.get((kind, request_id))
        if upload and upload.target.workspace_id != workspace_id:
            return False
        self.discard(kind, request_id)
        return True

    def clear(self) -> None:
        """Drop connection-scoped partial uploads when the connection is lost."""
        self._uploads.clear()


def chunk_read(
    metadata: ReadMetadata, content: str
) -> tuple[list[protocol.HarnessReadFileChunk], protocol.HarnessReadFileResult]:
    """Return the ordered chunks of a large read and its result.

    A small read has no chunks: its result carries the content.
    """
    clean = normalize_base64(content or "")
    if not should_chunk(clean):
        return [], {**metadata, "content": clean}
    pieces = split_base64_chunks(clean)
    total = len(pieces)
    chunks: list[protocol.HarnessReadFileChunk] = [
        {**metadata, "index": index, "total_chunks": total, "content": piece}
        for index, piece in enumerate(pieces)
    ]
    return chunks, {**metadata, "content": "", "chunked": True, "total_chunks": total}
