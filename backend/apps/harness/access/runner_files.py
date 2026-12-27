"""Chunked workspace file reads and writes over the runner Socket.IO RPC."""

from __future__ import annotations

import abc
import asyncio
import base64
import binascii
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar, TypeVarTuple

import structlog
from typing_extensions import override

from apps.runners.services.infra.runner_requests import (
    RunnerRequest,
    explain_interruption,
)
from common.correlation_ids import new_correlation_id
from common.generated import realtime_runner as runner_events
from common.generated.realtime_runner import (
    FILE_CHUNK_B64_SIZE,
    FILE_READ_DEFAULT_BYTES,
    FILE_READ_MAX_BYTES,
    FILE_READ_MAX_CHUNKS,
    FILE_WRITE_MAX_BYTES,
)

from .base import (
    EmitFn,
    RunnerAccessorError,
    WorkspaceAccessor,
    sanitize_harness_path,
)
from .file_types import FileContent, guess_mime_type

log = structlog.get_logger(__name__)

P = TypeVar("P")
_Ts = TypeVarTuple("_Ts")

#: A runner reply payload (``harness:*_result``).
RunnerReply = dict[str, Any]

#: Max buffered base64 chars for one chunked harness read. 100 MiB of raw
#: bytes encode to ~139.81 M base64 chars; cap slightly above so valid
#: reads up to the runner's absolute read cap fit, but unbounded streams
#: fail closed. Requests pass their negotiated ``max_size`` (runner
#: default 5 MiB when omitted); explicit values may go up to 100 MiB.
HARNESS_READ_MAX_CHARS = 141 * 1024 * 1024


#: Max decoded bytes for a chunked harness write: the contract's write limit,
#: which the runner enforces too, so the backend never buffers more.
HARNESS_WRITE_MAX_BYTES = FILE_WRITE_MAX_BYTES


#: Max raw bytes for one chunked harness read: the contract's absolute read
#: cap, so the backend never buffers more than the runner can legitimately send.
HARNESS_READ_MAX_BYTES = FILE_READ_MAX_BYTES


#: Default read budget (raw bytes) when the caller passes max_size=None: the
#: contract's default, not the absolute cap. Explicit max_size may still go up
#: to HARNESS_READ_MAX_BYTES.
HARNESS_READ_DEFAULT_BYTES = FILE_READ_DEFAULT_BYTES


#: Seconds without a reply after which a file is sent once more: a base, and
#: more for every chunk of it.
_WRITE_PATIENCE = 10.0
_CHUNK_PATIENCE = 1.0


def resolve_future(future: asyncio.Future[RunnerReply], data: RunnerReply) -> None:
    """Set *future* result if it is still waiting."""
    if not future.done():
        future.set_result(data)


def resolve_future_exception(
    future: asyncio.Future[RunnerReply], exc: BaseException
) -> None:
    """Fail *future* with *exc* if it is still waiting."""
    if not future.done():
        future.set_exception(exc)


def raise_for_error(result: RunnerReply, operation: str) -> None:
    """Raise RunnerAccessorError when the runner reported an error."""
    error = explain_interruption(result, "error").get("error")
    if error:
        raise RunnerAccessorError(f"{operation} failed: {error}")


def read_limit(max_size: int | None) -> int:
    """Return the raw byte budget of a read (the default when out of range)."""
    if max_size is None or max_size <= 0 or max_size > HARNESS_READ_MAX_BYTES:
        return HARNESS_READ_DEFAULT_BYTES
    return max_size


def _read_failure(reason: str) -> RunnerAccessorError:
    return RunnerAccessorError(f"harness:read_file failed: {reason}")


@dataclass
class ReadTransfer:
    """Reassembly state of one chunked harness read.

    The first chunk (or an overtaking final) pins a strictly validated
    ``total_chunks`` (1..``FILE_READ_MAX_CHUNKS``); every later message
    must repeat the same total, workspace and path. Size caps fail closed.
    A repeated request answers once more: equal messages count once.
    """

    workspace_id: str
    path: str
    max_chars: int
    total_chunks: int = 0
    chunks: dict[int, str] = field(default_factory=dict[int, str])
    buffered: int = 0
    #: Validated chunked final result; set by :meth:`accept_final`.
    final: RunnerReply | None = None
    #: The runner process that reads the file.
    source: str = ""

    def read_by(self, source: str) -> None:
        """Start over when another runner process reads the file from now on."""
        if source == self.source:
            return
        self.source = source
        self.total_chunks = self.buffered = 0
        self.chunks = {}
        self.final = None

    def progress(self) -> int:
        """Return how much has arrived."""
        return self.buffered

    @property
    def missing(self) -> int:
        """Return how many announced chunks are not buffered."""
        return sum(1 for i in range(self.total_chunks) if i not in self.chunks)

    @property
    def ready(self) -> bool:
        """Whether the final and every announced chunk are in.

        Chunk indices are validated in range and unique, so the count alone
        proves completeness.
        """
        return (
            self.final is not None
            and bool(self.total_chunks)
            and len(self.chunks) == self.total_chunks
        )

    def joined(self) -> str:
        """Return the chunks joined in order."""
        return "".join(self.chunks[i] for i in range(self.total_chunks))

    def _check_total(self, total: int) -> None:
        if total <= 0 or total > FILE_READ_MAX_CHUNKS:
            raise _read_failure("invalid total_chunks")
        if self.total_chunks and self.total_chunks != total:
            raise _read_failure("chunk total mismatch")

    def _check_identity(self, data: RunnerReply) -> None:
        if str(data.get("workspace_id", "")) != self.workspace_id:
            raise _read_failure("workspace mismatch")
        if str(data.get("path", "")) != self.path:
            raise _read_failure("path mismatch")

    def accept_final(self, data: RunnerReply) -> None:
        """Pin the final result's metadata; it may overtake every chunk."""
        if self.final is not None:
            if data != self.final:
                raise _read_failure("the file changed while it was read")
            return
        try:
            total = int(data.get("total_chunks", 0))
        except (TypeError, ValueError) as exc:
            raise _read_failure("invalid total_chunks") from exc
        self._check_total(total)
        self._check_identity(data)
        self.total_chunks = total
        self.final = data

    def store_chunk(self, data: RunnerReply) -> None:
        """Validate and buffer one ``harness:read_file_chunk`` slice."""
        try:
            index = int(data.get("index", -1))
            total = int(data.get("total_chunks", -1))
        except (TypeError, ValueError) as exc:
            raise _read_failure("invalid chunk index") from exc
        self._check_total(total)
        # The first chunk pins the announced total.
        self.total_chunks = total
        self._check_identity(data)
        if index < 0 or index >= total:
            raise _read_failure("chunk index out of range")
        clean = "".join(str(data.get("content", "")).split())
        if index in self.chunks:
            if self.chunks[index] != clean:
                raise _read_failure("the file changed while it was read")
            return
        if not clean:
            raise _read_failure("empty chunk")
        if len(clean) > FILE_CHUNK_B64_SIZE:
            raise _read_failure("chunk too large")
        if self.buffered + len(clean) > self.max_chars:
            raise _read_failure("transfer too large")
        self.chunks[index] = clean
        self.buffered += len(clean)

    def incomplete(self) -> RunnerAccessorError:
        """Return the error of a transfer that ended with chunks missing."""
        return _read_failure(
            f"incomplete transfer (missing {self.missing} of {self.total_chunks} chunks)"
        )


def _decode_content(result: RunnerReply) -> bytes:
    raw_content = "".join(str(result.get("content", "")).split())
    try:
        return base64.b64decode(raw_content, validate=True) if raw_content else b""
    except binascii.Error as exc:
        raise _read_failure("invalid base64 payload") from exc


def _reported_size(result: RunnerReply, content: bytes) -> int:
    size = result.get("size", len(content))
    if isinstance(size, bool):
        raise _read_failure("invalid size metadata")
    try:
        reported = int(size)
    except (TypeError, ValueError) as exc:
        raise _read_failure("invalid size metadata") from exc
    if reported < 0 or reported > HARNESS_READ_MAX_BYTES:
        raise _read_failure("size out of range")
    return reported


def file_content(result: RunnerReply, path: str, max_size: int | None) -> FileContent:
    """Build the content of a read reply after plausibility checks.

    Size must be a finite non-negative int within the effective cap; decoded
    bytes must equal size for complete reads, or be a non-empty prefix of
    size for truncated reads (empty files are only valid non-truncated).
    """
    content = _decode_content(result)
    reported_size = _reported_size(result, content)
    if len(content) > read_limit(max_size):
        raise _read_failure("payload exceeds requested max_size")
    truncated = bool(result.get("truncated", False))
    if truncated and (reported_size == 0 or len(content) == 0):
        raise _read_failure("truncated payload must be non-empty")
    if len(content) > reported_size or (
        not truncated and len(content) != reported_size
    ):
        raise _read_failure("size mismatch")
    return FileContent(
        content=content,
        size=reported_size,
        truncated=truncated,
        mime=str(result.get("mime_type") or guess_mime_type(path)),
    )


def chunk_b64_slices(payload_b64: str) -> list[str]:
    """Split whitespace-free base64 into 256 KiB slices (4-char aligned)."""
    clean = "".join(payload_b64.split())
    size = FILE_CHUNK_B64_SIZE - (FILE_CHUNK_B64_SIZE % 4)
    return [clean[i : i + size] for i in range(0, len(clean), size)]


class RunnerFileTransfer(WorkspaceAccessor):
    """Chunked ``harness:read_file``/``write_file`` transfers of the accessor.

    The concrete accessor owns request correlation (the abstract hooks
    below); this part owns the transfer protocol.
    """

    _emit: EmitFn
    _pending: dict[str, asyncio.Future[RunnerReply]]
    _file_chunks: dict[str, ReadTransfer]

    @abc.abstractmethod
    def _schedule(self, callback: Callable[[*_Ts], None], *args: *_Ts) -> None:
        """Run *callback* on the accessor's loop (thread-safe)."""

    @abc.abstractmethod
    def _resolve_timeout(self, timeout: float | None) -> float:
        """Return the effective timeout for a call."""

    @abc.abstractmethod
    def _answer(
        self, event: str, request: RunnerRequest[RunnerReply], deadline: float
    ) -> Awaitable[RunnerReply]:
        """Return the reply of *request*, cancelled at the runner without one."""

    @abc.abstractmethod
    def _runner_process(self) -> str:
        """Return the runner process that gets requests now (empty: unknown)."""

    async def _send(
        self,
        event: runner_events.BackendToRunnerEvent[P]
        | runner_events.BackendToRunnerCall[P, Any],
        payload: P,
    ) -> None:
        """Send a catalogue event to the workspace's runner."""
        await self._emit(event, payload)

    def deliver_result(self, data: RunnerReply) -> bool:
        """Resolve the pending unary request future for *data*.

        Final results of chunked reads go through :meth:`_accept_read_final`,
        which holds the future back until every announced chunk is buffered.
        """
        request_id = str(data.get("request_id", ""))
        future = self._pending.get(request_id)
        if future is None or future.done():
            log.warning("harness_result_no_pending", request_id=request_id)
            return False
        transfer = self._file_chunks.get(request_id)
        if transfer is not None:
            self._schedule(self._accept_read_final, request_id, future, transfer, data)
            return True
        self._schedule(resolve_future, future, data)
        return True

    def _accept_read_final(
        self,
        request_id: str,
        future: asyncio.Future[RunnerReply],
        transfer: ReadTransfer,
        data: RunnerReply,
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
        self._apply(request_id, future, transfer, transfer.accept_final, data)

    def deliver_file_chunk(self, data: RunnerReply) -> bool:
        """Buffer one ``harness:read_file_chunk`` slice for *data*.

        Any violation drops the whole transfer and fails the pending read
        future with a small error instead of buffering unbounded data.
        """
        request_id = str(data.get("request_id", ""))
        future = self._pending.get(request_id)
        transfer = self._file_chunks.get(request_id)
        if future is None or future.done() or transfer is None:
            log.warning("harness_file_chunk_no_pending", request_id=request_id)
            return False
        self._schedule(
            self._apply, request_id, future, transfer, transfer.store_chunk, data
        )
        return True

    def _apply(
        self,
        request_id: str,
        future: asyncio.Future[RunnerReply],
        transfer: ReadTransfer,
        step: Callable[[RunnerReply], None],
        data: RunnerReply,
    ) -> None:
        """Apply one transfer message (on loop); complete or fail the read."""
        try:
            step(data)
        except RunnerAccessorError as exc:
            self._file_chunks.pop(request_id, None)
            resolve_future_exception(future, exc)
            return
        if transfer.ready and transfer.final is not None:
            resolve_future(future, transfer.final)

    @override
    async def read_file(
        self,
        path: str,
        max_size: int | None = None,
    ) -> FileContent:
        """Read a file from the workspace VM.

        Returns complete bytes up to *max_size*. The runner sends large
        payloads as ordered ``harness:read_file_chunk`` slices plus a
        metadata-only final result; small payloads arrive inline. Incomplete
        or invalid chunk streams fail closed and clean up routing state.
        """
        safe_path = sanitize_harness_path(path, self.guest)
        request_id = new_correlation_id()
        result = await self._await_chunked_read_result(
            request_id,
            {
                "request_id": request_id,
                "workspace_id": self.workspace_id,
                "path": safe_path,
                "max_size": max_size,
            },
        )
        raise_for_error(result, "harness:read_file")
        return file_content(result, safe_path, max_size)

    async def _await_chunked_read_result(
        self, request_id: str, payload: runner_events.HarnessReadFile
    ) -> RunnerReply:
        """Emit ``harness:read_file`` and reassemble chunked replies.

        Registers a bounded chunk buffer for *request_id*, waits until the
        final ``harness:read_file_result`` and every announced chunk have
        arrived (in any order), then joins ``total_chunks`` slices in order
        (or uses the inline ``content`` when the runner sent a small
        payload). Chunks still missing when the read times out after the
        final fail as an incomplete transfer.
        """
        timeout_s = self._resolve_timeout(None)
        # Pin transfer identity up front; the first chunk pins the announced
        # total. max_chars follows the negotiated read cap: the runner default
        # of 5 MiB applies when max_size is omitted; an explicit max_size may
        # go up to the absolute 100 MiB cap.
        transfer = ReadTransfer(
            workspace_id=payload["workspace_id"],
            path=payload["path"],
            max_chars=min(
                HARNESS_READ_MAX_CHARS,
                (read_limit(payload.get("max_size")) + 2) // 3 * 4 + 4,
            ),
        )
        self._file_chunks[request_id] = transfer

        async def send() -> None:
            transfer.read_by(self._runner_process())
            await self._send(runner_events.HARNESS_READ_FILE, payload)

        request = RunnerRequest[RunnerReply](
            request_id,
            send,
            asyncio.get_running_loop().create_future(),
            progress=transfer.progress,
        )
        try:
            result = await self._answer(
                runner_events.HARNESS_READ_FILE, request, timeout_s
            )
        except TimeoutError as exc:
            if transfer.final is not None:
                # The runner finished, but chunks never reached us.
                raise transfer.incomplete() from exc
            raise TimeoutError(
                f"Harness request 'harness:read_file' timed out after {timeout_s:.1f}s"
            ) from exc
        if result.get("error") or not result.get("chunked"):
            # Runner failure, or a small payload sent inline.
            return result
        # The future resolved only with every chunk buffered; re-check anyway.
        if not transfer.total_chunks or transfer.missing:
            raise transfer.incomplete()
        # The runner announces total_chunks with metadata; keep it.
        return {**result, "content": transfer.joined()}

    @override
    async def write_file(
        self,
        path: str,
        content: bytes,
        mode: int = 0o644,
    ) -> None:
        """Write a file atomically into the workspace VM.

        All writes use start/chunk/finish with bounded base64 slices.
        Empty files announce zero chunks and finish without a chunk event.
        A write that may be lost is sent again completely.
        """
        safe_path = sanitize_harness_path(path, self.guest)
        # Exact raw cap: len(content) decides, no base64 slack involved.
        # Exactly 10 MiB is allowed, 10 MiB + 1 byte is rejected.
        if len(content) > HARNESS_WRITE_MAX_BYTES:
            raise ValueError(
                f"content exceeds maximum size of {HARNESS_WRITE_MAX_BYTES} bytes"
            )
        slices = chunk_b64_slices(base64.b64encode(content).decode("ascii"))
        timeout_s = self._resolve_timeout(None)
        request_id = new_correlation_id()

        async def send() -> None:
            await self._send_write(request_id, safe_path, mode, slices)

        # A runner that misses a part of it does not answer.
        request = RunnerRequest[RunnerReply](
            request_id,
            send,
            asyncio.get_running_loop().create_future(),
            patience=_WRITE_PATIENCE + _CHUNK_PATIENCE * len(slices),
        )
        try:
            result = await self._answer("harness file write", request, timeout_s)
        except TimeoutError as exc:
            raise TimeoutError(
                f"Harness file write timed out after {timeout_s:.1f}s"
            ) from exc
        raise_for_error(result, "harness file write")

    async def _send_write(
        self, request_id: str, path: str, mode: int, slices: list[str]
    ) -> None:
        """Send the start, chunk and finish events of one file write."""
        identity: runner_events.HarnessWriteFileFinish = {
            "request_id": request_id,
            "workspace_id": self.workspace_id,
            "path": path,
        }
        total = len(slices)
        await self._send(
            runner_events.HARNESS_WRITE_FILE_START,
            {**identity, "mode": mode, "total_chunks": total},
        )
        for index, piece in enumerate(slices):
            await self._send(
                runner_events.HARNESS_WRITE_FILE_CHUNK,
                {**identity, "index": index, "total_chunks": total, "content": piece},
            )
        await self._send(runner_events.HARNESS_WRITE_FILE_FINISH, identity)
