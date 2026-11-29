"""Chunked workspace file reads and writes over the runner Socket.IO RPC."""

from __future__ import annotations

import asyncio
import base64
import uuid
from typing import Any

import structlog

from .base import (
    RunnerAccessorError,
    sanitize_harness_path,
)
from .file_types import FileContent, guess_mime_type

log = structlog.get_logger(__name__)

#: Max buffered base64 chars for one chunked harness read. 100 MiB of raw
#: bytes encode to ~139.81 M base64 chars; cap slightly above so valid
#: reads up to the runner's absolute read cap fit, but unbounded streams
#: fail closed. Requests pass their negotiated ``max_size`` (runner
#: default 5 MiB when omitted); explicit values may go up to 100 MiB.
HARNESS_READ_MAX_CHARS = 141 * 1024 * 1024

#: Max chunks for one chunked harness read. 100 MiB of raw bytes encode
#: to ~534 chunks at 256 KiB base64; the cap leaves headroom for padding
#: while rejecting unbounded ``total_chunks`` announcements.
HARNESS_READ_MAX_CHUNKS = 560


#: Max decoded bytes for a chunked harness write. Matches the runner's
#: ``FILE_UPLOAD_MAX_SIZE`` (10 MiB) so the backend never buffers more.
HARNESS_WRITE_MAX_BYTES = 10 * 1024 * 1024


#: Max raw bytes for one chunked harness read. Matches the runner's
#: absolute read cap so the backend never buffers more than the runner
#: can legitimately send.
HARNESS_READ_MAX_BYTES = 100 * 1024 * 1024


#: Default read budget (raw bytes) when the caller passes max_size=None.
#: Mirrors the runner's FILE_READ_DEFAULT_MAX_SIZE (5 MiB) — NOT the
#: absolute 100 MiB cap. Explicit max_size may still go up to 100 MiB.
HARNESS_READ_DEFAULT_BYTES = 5 * 1024 * 1024

#: Base64 characters per chunk event on the harness file channel. Mirrors
#: ``CHUNK_B64_SIZE`` in ``runner/src/interfaces/file_transfers.py`` and
#: ``FILE_CHUNK_B64_SIZE`` in ``packages/chat-core/src/fileChunks.ts``.
HARNESS_CHUNK_B64_SIZE = 256 * 1024


def resolve_future(
    future: asyncio.Future[dict[str, Any]], data: dict[str, Any]
) -> None:
    """Set *future* result if it is still waiting."""
    if not future.done():
        future.set_result(data)


def resolve_future_exception(
    future: asyncio.Future[dict[str, Any]], exc: BaseException
) -> None:
    """Fail *future* with *exc* if it is still waiting."""
    if not future.done():
        future.set_exception(exc)


class RunnerFileTransfer:
    """Chunked ``harness:read_file``/``write_file`` transfers of the accessor."""

    def _accept_read_final(
        self,
        request_id: str,
        future: asyncio.Future[dict[str, Any]],
        state: dict[str, Any],
        data: dict[str, Any],
    ) -> None:
        """Record the final ``harness:read_file_result`` of a read (on loop).

        The runner emits all chunks before the final result, but the
        backend does not preserve that order: Socket.IO handles every event
        in its own task and the reply relay publishes concurrently over a
        Redis connection pool. A chunked final therefore only pins and
        validates the transfer metadata; the read completes once the last
        chunk is buffered, whichever arrives last.
        """
        if data.get("error") or not data.get("chunked"):
            # Runner failure or a small payload sent inline.
            resolve_future(future, data)
            return
        try:
            if state.get("final") is not None:
                raise RunnerAccessorError(
                    "harness:read_file failed: duplicate final result"
                )
            try:
                total = int(data.get("total_chunks", 0))
            except (TypeError, ValueError) as exc:
                raise RunnerAccessorError(
                    "harness:read_file failed: invalid total_chunks"
                ) from exc
            if total <= 0 or total > HARNESS_READ_MAX_CHUNKS:
                raise RunnerAccessorError(
                    "harness:read_file failed: invalid total_chunks"
                )
            # The final metadata must match the pinned chunk stream; when
            # it overtook every chunk, it pins the total itself.
            pinned = int(state.get("total_chunks", 0) or 0)
            if pinned and pinned != total:
                raise RunnerAccessorError(
                    "harness:read_file failed: chunk total mismatch"
                )
            if str(data.get("workspace_id", "")) != str(state.get("workspace_id", "")):
                raise RunnerAccessorError(
                    "harness:read_file failed: workspace mismatch"
                )
            if str(data.get("path", "")) != str(state.get("path", "")):
                raise RunnerAccessorError("harness:read_file failed: path mismatch")
        except RunnerAccessorError as exc:
            self._file_chunks.pop(request_id, None)
            resolve_future_exception(future, exc)
            return
        state["total_chunks"] = total
        state["final"] = data
        self._complete_read_if_ready(future, state)

    @staticmethod
    def _complete_read_if_ready(
        future: asyncio.Future[dict[str, Any]],
        state: dict[str, Any],
    ) -> None:
        """Resolve a chunked read once its final and all chunks are in."""
        final = state.get("final")
        total = int(state.get("total_chunks", 0) or 0)
        if final is None or not total:
            return
        # Chunk indices are validated in range and unique, so the count
        # alone proves completeness.
        if len(state["chunks"]) == total:
            resolve_future(future, final)

    def _deliver_file_chunk(self, data: dict[str, Any]) -> bool:
        """Buffer one ``harness:read_file_chunk`` slice for *data*.

        The first chunk pins a strictly validated ``total_chunks``
        (1..``HARNESS_READ_MAX_CHUNKS``); every chunk must repeat the
        same total, workspace, and path. Per-chunk and total size caps
        are fail-closed: any violation drops the whole transfer and
        fails the pending read future with a small error instead of
        buffering unbounded data.
        """
        request_id = str(data.get("request_id", ""))
        future = self._pending.get(request_id)
        state = self._file_chunks.get(request_id)
        if future is None or future.done() or state is None:
            log.warning("harness_file_chunk_no_pending", request_id=request_id)
            return False

        def _store() -> None:
            try:
                try:
                    index = int(data.get("index", -1))
                    total = int(data.get("total_chunks", -1))
                except (TypeError, ValueError) as exc:
                    raise RunnerAccessorError(
                        "harness:read_file failed: invalid chunk index"
                    ) from exc
                if total <= 0 or total > HARNESS_READ_MAX_CHUNKS:
                    raise RunnerAccessorError(
                        "harness:read_file failed: invalid total_chunks"
                    )
                pinned = state.get("total_chunks") or 0
                if not pinned:
                    # First chunk pins the announced total.
                    state["total_chunks"] = total
                    pinned = total
                elif total != pinned:
                    raise RunnerAccessorError(
                        "harness:read_file failed: chunk total mismatch"
                    )
                if str(data.get("workspace_id", "")) != str(
                    state.get("workspace_id", "")
                ):
                    raise RunnerAccessorError(
                        "harness:read_file failed: workspace mismatch"
                    )
                if str(data.get("path", "")) != str(state.get("path", "")):
                    raise RunnerAccessorError("harness:read_file failed: path mismatch")
                if index < 0 or index >= pinned:
                    raise RunnerAccessorError(
                        "harness:read_file failed: chunk index out of range"
                    )
                if index in state["chunks"]:
                    raise RunnerAccessorError(
                        "harness:read_file failed: duplicate chunk"
                    )
                clean = "".join(str(data.get("content", "")).split())
                if not clean:
                    raise RunnerAccessorError("harness:read_file failed: empty chunk")
                if len(clean) > HARNESS_CHUNK_B64_SIZE:
                    raise RunnerAccessorError(
                        "harness:read_file failed: chunk too large"
                    )
                max_chars = int(state.get("max_chars", HARNESS_READ_MAX_CHARS))
                if state["buffered"] + len(clean) > max_chars:
                    raise RunnerAccessorError(
                        "harness:read_file failed: transfer too large"
                    )
                state["chunks"][index] = clean
                state["buffered"] += len(clean)
            except Exception as exc:
                self._file_chunks.pop(request_id, None)
                resolve_future_exception(future, exc)
                return
            # The final result may have overtaken this chunk.
            self._complete_read_if_ready(future, state)

        self._schedule(_store)
        return True

    async def read_file(
        self,
        path: str,
        max_size: int | None = None,
    ) -> FileContent:
        """Read a file from the workspace VM.

        The public contract is unchanged: returns complete bytes up to
        *max_size*. The runner sends large payloads as ordered
        ``harness:read_file_chunk`` slices plus a metadata-only final
        result; small payloads arrive inline. Incomplete or invalid chunk
        streams fail closed and clean up routing state.
        """
        safe_path = sanitize_harness_path(path, self.guest)
        request_id = uuid.uuid4().hex
        result = await self._await_chunked_read_result(
            request_id,
            {
                "request_id": request_id,
                "workspace_id": self.workspace_id,
                "path": safe_path,
                "max_size": max_size,
            },
            None,
        )
        self._raise_for_error(result, "harness:read_file")
        raw_content = "".join(str(result.get("content", "")).split())
        try:
            content = (
                base64.b64decode(raw_content, validate=True) if raw_content else b""
            )
        except Exception as exc:
            raise RunnerAccessorError(
                "harness:read_file failed: invalid base64 payload"
            ) from exc
        # Plausibility against runner metadata: size must be a finite
        # non-negative int within the effective cap; decoded bytes must
        # equal size for complete reads, or be a non-empty prefix of size
        # for truncated reads (empty files are only valid non-truncated).
        try:
            effective_limit = (
                int(max_size) if max_size is not None else HARNESS_READ_DEFAULT_BYTES
            )
        except (TypeError, ValueError):
            effective_limit = HARNESS_READ_DEFAULT_BYTES
        if effective_limit <= 0 or effective_limit > HARNESS_READ_MAX_BYTES:
            effective_limit = HARNESS_READ_DEFAULT_BYTES
        try:
            reported_size = int(result.get("size", len(content)))
        except (TypeError, ValueError) as exc:
            raise RunnerAccessorError(
                "harness:read_file failed: invalid size metadata"
            ) from exc
        if isinstance(result.get("size"), bool):
            raise RunnerAccessorError("harness:read_file failed: invalid size metadata")
        if reported_size < 0 or reported_size > HARNESS_READ_MAX_BYTES:
            raise RunnerAccessorError("harness:read_file failed: size out of range")
        if len(content) > effective_limit:
            raise RunnerAccessorError(
                "harness:read_file failed: payload exceeds requested max_size"
            )
        truncated = bool(result.get("truncated", False))
        if truncated:
            if reported_size == 0 or len(content) == 0:
                raise RunnerAccessorError(
                    "harness:read_file failed: truncated payload must be non-empty"
                )
            if len(content) > reported_size:
                raise RunnerAccessorError("harness:read_file failed: size mismatch")
        elif len(content) != reported_size:
            raise RunnerAccessorError("harness:read_file failed: size mismatch")
        mime = str(result.get("mime_type") or guess_mime_type(safe_path))
        return FileContent(
            content=content,
            size=reported_size,
            truncated=truncated,
            mime=mime,
        )

    async def _await_chunked_read_result(
        self,
        request_id: str,
        payload: dict[str, Any],
        timeout: float | None,
    ) -> dict[str, Any]:
        """Emit ``harness:read_file`` and reassemble chunked replies.

        Registers a bounded chunk buffer for *request_id*, waits until the
        final ``harness:read_file_result`` and every announced chunk have
        arrived (in any order), then joins ``total_chunks`` slices in order
        (or uses the inline ``content`` when the runner sent a small
        payload). Chunks still missing when the read
        times out after the final fail as an incomplete transfer.
        """
        timeout_s = self._resolve_timeout(timeout)
        future: asyncio.Future[dict[str, Any]] = (
            asyncio.get_running_loop().create_future()
        )
        self._register(request_id, future=future)
        # Pin transfer identity up front; the first chunk pins the
        # announced total. max_chars follows the negotiated read cap:
        # the runner default of 5 MiB applies when max_size is omitted;
        # an explicit max_size may go up to the absolute 100 MiB cap.
        try:
            read_limit = (
                int(payload.get("max_size"))
                if payload.get("max_size") is not None
                else HARNESS_READ_DEFAULT_BYTES
            )
        except (TypeError, ValueError):
            read_limit = HARNESS_READ_DEFAULT_BYTES
        if read_limit <= 0 or read_limit > HARNESS_READ_MAX_BYTES:
            read_limit = HARNESS_READ_DEFAULT_BYTES
        max_chars = (read_limit + 2) // 3 * 4 + 4
        self._file_chunks[request_id] = {
            "total_chunks": 0,
            "chunks": {},
            "buffered": 0,
            "meta": {},
            "workspace_id": str(payload.get("workspace_id", "")),
            "path": str(payload.get("path", "")),
            "max_chars": max_chars,
            # Validated chunked final; set by _accept_read_final.
            "final": None,
        }
        state = self._file_chunks[request_id]
        completed = False
        try:
            await self._emit("harness:read_file", payload)
            result = await asyncio.wait_for(future, timeout_s)
            completed = True
            if result.get("error"):
                return result
            if result.get("chunked"):
                # _accept_read_final validated the metadata and the future
                # resolved only with every chunk buffered; re-check anyway.
                total = int(state.get("total_chunks", 0) or 0)
                chunks: dict[int, str] = state["chunks"]
                missing = self._missing_chunks(state)
                if not total or missing:
                    raise RunnerAccessorError(
                        "harness:read_file failed: incomplete transfer "
                        f"(missing {missing} of {total} chunks)"
                    )
                joined = "".join(chunks[i] for i in range(total))
                merged = dict(result)
                merged["content"] = joined
                # The runner announces total_chunks with metadata; keep it.
                return merged
            # Small payload sent inline.
            return result
        except TimeoutError as exc:
            if state.get("final") is not None:
                # The runner finished, but chunks never reached us.
                raise RunnerAccessorError(
                    "harness:read_file failed: incomplete transfer "
                    f"(missing {self._missing_chunks(state)} of "
                    f"{state['total_chunks']} chunks)"
                ) from exc
            raise TimeoutError(
                f"Harness request 'harness:read_file' timed out after {timeout_s:.1f}s"
            ) from exc
        finally:
            self._unregister(request_id)
            if not completed:
                future.cancel()
                await self._emit_cancel(request_id)

    @staticmethod
    def _missing_chunks(state: dict[str, Any]) -> int:
        """Return how many announced chunks of a read are not buffered."""
        total = int(state.get("total_chunks", 0) or 0)
        chunks = state.get("chunks", {})
        return sum(1 for i in range(total) if i not in chunks)

    @staticmethod
    def _chunk_b64_slices(payload_b64: str) -> list[str]:
        """Split whitespace-free base64 into 256 KiB slices (4-char aligned)."""
        clean = "".join(payload_b64.split())
        size = HARNESS_CHUNK_B64_SIZE - (HARNESS_CHUNK_B64_SIZE % 4)
        if not clean:
            return []
        return [clean[i : i + size] for i in range(0, len(clean), size)]

    async def write_file(
        self,
        path: str,
        content: bytes,
        mode: int = 0o644,
    ) -> None:
        """Write a file atomically into the workspace VM.

        All writes use start/chunk/finish with bounded base64 slices.
        Empty files announce zero chunks and finish without a chunk event.
        """
        safe_path = sanitize_harness_path(path, self.guest)
        if not isinstance(content, (bytes, bytearray)):
            raise ValueError("content must be bytes")
        # Exact raw cap: len(content) decides, no base64 slack involved.
        # Exactly 10 MiB is allowed, 10 MiB + 1 byte is rejected.
        if len(content) > HARNESS_WRITE_MAX_BYTES:
            raise ValueError(
                f"content exceeds maximum size of {HARNESS_WRITE_MAX_BYTES} bytes"
            )
        payload_b64 = base64.b64encode(bytes(content)).decode("ascii")
        request_id = uuid.uuid4().hex
        slices = self._chunk_b64_slices(payload_b64)
        total = len(slices)
        completion: asyncio.Future[dict[str, Any]] = (
            asyncio.get_running_loop().create_future()
        )
        self._register(request_id, future=completion)
        completed = False
        try:
            await self._emit(
                "harness:write_file_start",
                {
                    "request_id": request_id,
                    "workspace_id": self.workspace_id,
                    "path": safe_path,
                    "mode": mode,
                    "total_chunks": total,
                },
            )
            for index, piece in enumerate(slices):
                await self._emit(
                    "harness:write_file_chunk",
                    {
                        "request_id": request_id,
                        "workspace_id": self.workspace_id,
                        "path": safe_path,
                        "index": index,
                        "total_chunks": total,
                        "content": piece,
                    },
                )
            await self._emit(
                "harness:write_file_finish",
                {
                    "request_id": request_id,
                    "workspace_id": self.workspace_id,
                    "path": safe_path,
                },
            )
            timeout_s = self._resolve_timeout(None)
            result = await asyncio.wait_for(completion, timeout_s)
            completed = True
            self._raise_for_error(result, "harness file write")
        except TimeoutError as exc:
            raise TimeoutError(
                f"Harness file write timed out after {self._resolve_timeout(None):.1f}s"
            ) from exc
        finally:
            self._unregister(request_id)
            if not completed:
                completion.cancel()
                await self._emit_cancel(request_id)
