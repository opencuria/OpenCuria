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
from collections.abc import Mapping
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


def _as_int(value: object) -> int:
    """Convert a wire number like ``int()``; reject other types with TypeError."""
    if isinstance(value, (int, float, str, bytes, bytearray)):
        return int(value)
    raise TypeError(f"expected a number, got {type(value).__name__}")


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
    """One announced chunk of an upload, as the backend sent it (unvalidated)."""

    workspace_id: str
    path: str
    index: object
    total_chunks: object
    content: object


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
    def parse_total_chunks(raw: object) -> int:
        """Parse and bound a start announcement using the upload chunk cap."""
        try:
            total = _as_int(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid total_chunks for transfer") from exc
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
        """Reserve a validated transfer in the shared 16-upload buffer budget."""
        key = (kind, request_id)
        if key in self._uploads:
            raise ValueError("write already in progress")
        if len(self._uploads) >= 16:
            raise ValueError("too many concurrent uploads")
        self._uploads[key] = _PendingUpload(
            target=target,
            total_chunks=total_chunks,
            max_size=max_size,
            created_at=time.monotonic(),
        )

    def append(self, kind: UploadKind, request_id: str, chunk: UploadChunk) -> None:
        """Validate and buffer one chunk; callers discard on protocol errors."""
        upload = self._uploads.get((kind, request_id))
        if upload is None:
            raise ValueError("unknown upload transfer")
        self._check_target(upload, chunk.workspace_id, chunk.path, label="upload")
        index_n = self._chunk_index(upload, chunk)
        clean = normalize_base64(str(chunk.content or ""))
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
        announcement: Mapping[str, object],
    ) -> tuple[UploadTarget, str]:
        """Consume a complete upload, preserving namespace-specific wire errors."""
        key = (kind, request_id)
        upload = self._uploads.get(key)
        label = "write"
        if upload is None:
            raise ValueError(f"unknown {label} transfer")
        self._check_target(upload, workspace_id, path, label=label)
        announced = announcement.get("total_chunks", upload.total_chunks)
        try:
            announced_n = _as_int(announced)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid total_chunks for {label}") from exc
        if announced_n != upload.total_chunks:
            raise ValueError(f"total_chunks mismatch for {label}")
        self._uploads.pop(key)
        total = upload.total_chunks
        missing = [i for i in range(total) if i not in upload.chunks]
        if missing:
            raise ValueError(
                f"incomplete upload: missing {len(missing)} of {total} chunks"
            )
        return upload.target, "".join(upload.chunks[i] for i in range(total))

    @staticmethod
    def _chunk_index(upload: _PendingUpload, chunk: UploadChunk) -> int:
        """Return the chunk's index once it is new and within the transfer."""
        try:
            index_n = _as_int(chunk.index)
            total_n = _as_int(chunk.total_chunks)
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid chunk index/total") from exc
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

    def cancel(self, kind: UploadKind, request_id: str, workspace_id: object) -> None:
        """Cancel only a transfer matching the namespace, request and workspace."""
        upload = self._uploads.get((kind, request_id))
        if upload and upload.target.workspace_id == workspace_id:
            self.discard(kind, request_id)

    def clear(self) -> None:
        """Drop connection-scoped partial uploads when the connection is lost."""
        self._uploads.clear()


async def emit_chunked_read(
    emit: protocol.RunnerToBackendEventEmitter, metadata: ReadMetadata, content: str
) -> None:
    """Emit an inline read result, or ordered chunks and a metadata-only result."""
    clean = normalize_base64(content or "")
    if not should_chunk(clean):
        await emit(protocol.HARNESS_READ_FILE_RESULT, {**metadata, "content": clean})
        return
    chunks = split_base64_chunks(clean)
    total = len(chunks)
    for index, piece in enumerate(chunks):
        await emit(
            protocol.HARNESS_READ_FILE_CHUNK,
            {**metadata, "index": index, "total_chunks": total, "content": piece},
        )
    await emit(
        protocol.HARNESS_READ_FILE_RESULT,
        {**metadata, "content": "", "chunked": True, "total_chunks": total},
    )
