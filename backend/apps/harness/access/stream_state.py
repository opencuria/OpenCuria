"""Per-connection state and the byte-stream handle of runner streams."""

from __future__ import annotations

import asyncio
import enum
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypedDict

from typing_extensions import override

from common import stream_diagnostics

from .base import WorkspaceByteStream

if TYPE_CHECKING:
    from apps.runners.services.infra.runner_links import RunnerConnection

    from .stream_input import StreamWriter

#: Most queued chunks of a stream (at most ``WorkspaceByteStream.MAX_CHUNK_SIZE``
#: each).
STREAM_QUEUE_DEPTH = 64


#: Queued chunks from which output ACKs wait for the consumer. The runner
#: sends the next chunk only after an ACK, so a slow consumer (e.g. a phone
#: downloading through the app gateway) slows the stream down instead of
#: overflowing its queue.
STREAM_PAUSE_DEPTH = STREAM_QUEUE_DEPTH // 2


#: Queued bytes from which output ACKs wait for the consumer, and the most a
#: stream may queue: large chunks must not let one slow consumer hold the depth
#: limit times the chunk size in memory.
STREAM_PAUSE_BYTES = 4 * 1024 * 1024


STREAM_QUEUE_BYTES = 16 * 1024 * 1024


#: Longest an output ACK waits for the consumer; below the runner's ACK
#: timeout so a stalled consumer still ends in a full queue.
STREAM_PACE_TIMEOUT = 10.0


class StreamItem(TypedDict, total=False):
    """One queued stream event: an output chunk or the terminal close marker."""

    type: Literal["chunk", "closed"]
    stream: str
    data: bytes


class Intake(enum.Enum):
    """What became of an output chunk."""

    #: It is queued, or its bytes were known already.
    TAKEN = enum.auto()
    #: The consumer has to catch up first.
    FULL = enum.auto()
    #: Bytes before it are missing.
    GAP = enum.auto()


class StreamState:
    """Bookkeeping for one open :class:`RunnerByteStream` (used on its loop)."""

    __slots__ = (
        "close_error",
        "close_event",
        "closed",
        "connection_id",
        "drained",
        "exit_code",
        "kind",
        "managed",
        "opened_at",
        "queue",
        "queued_bytes",
        "received",
        "runner",
        "stderr_buf",
        "writer",
    )

    def __init__(
        self,
        connection_id: str,
        *,
        kind: Literal["process", "tcp"] = "process",
        managed: bool = False,
    ) -> None:
        self.connection_id = connection_id
        self.kind = kind
        self.managed = managed
        # The limits apply in accept(): the close marker always fits.
        self.queue: asyncio.Queue[StreamItem] = asyncio.Queue()
        self.closed = False
        self.close_error: str | None = None
        self.close_event = asyncio.Event()
        self.exit_code: int | None = None
        # Set while the consumer keeps up (fewer than STREAM_PAUSE_DEPTH
        # queued chunks) or the stream is closed; output ACKs wait for it.
        self.drained = asyncio.Event()
        self.drained.set()
        # Bounded stderr capture (newest bytes win) for failure
        # diagnosis. Only the sanitized excerpt ever reaches logs —
        # see ``get_stream_stderr_excerpt``.
        self.stderr_buf = bytearray()
        self.opened_at = 0.0
        #: Bytes taken so far: the position of the next one.
        self.received = {"stdout": 0, "stderr": 0}
        self.queued_bytes = 0
        #: The runner connection that has the stream; None: it is not open.
        self.runner: RunnerConnection | None = None
        #: Numbers the input for a runner that resumes its streams.
        self.writer: StreamWriter | None = None

    def accept(self, stream: str, data: bytes, position: int | None) -> Intake:
        """Queue the bytes of a chunk that are not known yet.

        Without a *position* (runners before 1.0) all of them are new.
        """
        expected = self.received[stream]
        if position is not None:
            if position > expected:
                return Intake.GAP
            data = data[expected - position :]
        if not data:
            return Intake.TAKEN
        if (
            self.queue.qsize() >= STREAM_QUEUE_DEPTH
            or self.queued_bytes + len(data) > STREAM_QUEUE_BYTES
        ):
            return Intake.FULL
        self.received[stream] = expected + len(data)
        if stream == "stderr":
            # Stderr stays out of the MCP stdout framing and is only ever
            # surfaced as a sanitized excerpt.
            self.append_stderr(data)
        self.queue.put_nowait({"type": "chunk", "stream": stream, "data": data})
        self.queued_bytes += len(data)
        self.update_drained()
        return Intake.TAKEN

    async def take(self) -> StreamItem:
        """Return the next queued event."""
        item = await self.queue.get()
        self.queued_bytes -= len(item.get("data", b""))
        self.update_drained()
        return item

    def finish(self, *, error: str | None = None, exit_code: int | None = None) -> None:
        """End the stream: its consumer gets what is queued, then the outcome."""
        if self.closed:
            return
        self.closed = True
        self.close_error = error
        self.exit_code = exit_code
        self.close_event.set()
        self.drained.set()
        self.queue.put_nowait({"type": "closed"})
        if self.writer is not None:
            self.writer.stop()

    def append_stderr(self, data: bytes) -> None:
        """Buffer bounded stderr bytes (newest win)."""
        self.stderr_buf.extend(data)
        overflow = len(self.stderr_buf) - stream_diagnostics.MAX_STDERR_BUFFER_BYTES
        if overflow > 0:
            del self.stderr_buf[:overflow]

    def stderr_excerpt(self) -> str:
        """Return the sanitized stderr excerpt (secret-free, bounded)."""
        return stream_diagnostics.sanitize_stderr_excerpt(bytes(self.stderr_buf))

    def diagnostics(self) -> dict[str, Any]:
        """Return secret-free lifecycle counters (never payload content)."""
        try:
            now = asyncio.get_running_loop().time()
        except RuntimeError:  # pragma: no cover -- no running loop
            now = self.opened_at
        return {
            "connection_id": self.connection_id,
            "closed": self.closed,
            "close_error": self.close_error,
            "exit_code": self.exit_code,
            "stdout_bytes": self.received["stdout"],
            "stderr_bytes": self.received["stderr"],
            "stderr_buffered": len(self.stderr_buf),
            "age_s": round(max(0.0, now - (self.opened_at or now)), 2),
            "stderr_excerpt": self.stderr_excerpt(),
        }

    def update_drained(self) -> None:
        """Track whether the consumer keeps up."""
        if self.closed or (
            self.queue.qsize() < STREAM_PAUSE_DEPTH
            and self.queued_bytes < STREAM_PAUSE_BYTES
        ):
            self.drained.set()
        else:
            self.drained.clear()


class StreamMux(Protocol):
    """Connection-multiplexed stream operations a :class:`RunnerByteStream` uses."""

    async def receive(self, connection_id: str) -> bytes:
        """Return the next stdout chunk of a connection; ``b""`` marks EOF."""
        ...

    async def send(self, connection_id: str, data: bytes) -> None:
        """Write raw bytes to a connection's stdin."""
        ...

    async def send_eof(self, connection_id: str) -> None:
        """Half-close a connection's stdin."""
        ...

    async def close(self, connection_id: str) -> None:
        """Close a connection."""
        ...

    async def wait_closed(self, connection_id: str) -> int | None:
        """Wait for a connection's remote close; return the exit code if known."""
        ...

    def idle(self, connection_id: str) -> bool:
        """Whether a connection is open with nothing left to receive."""
        ...


class RunnerByteStream(WorkspaceByteStream):
    """Runner-backed byte stream (one ``workspace:stream_*`` connection)."""

    def __init__(
        self,
        mux: StreamMux,
        workspace_id: str,
        connection_id: str,
        *,
        direct: bool = False,
    ) -> None:
        super().__init__(workspace_id, connection_id)
        self._mux = mux
        self._direct = direct
        self._closed_locally = False
        self._close_lock = asyncio.Lock()

    @property
    @override
    def direct(self) -> bool:
        return self._direct

    @property
    @override
    def idle(self) -> bool:
        return not self._closed_locally and self._mux.idle(self.connection_id)

    async def receive(self) -> bytes:
        """Return the next stdout chunk; ``b""`` marks clean EOF."""
        return await self._mux.receive(self.connection_id)

    async def send(self, data: bytes) -> None:
        """Write raw bytes to the stream stdin (bounded chunks)."""
        await self._mux.send(self.connection_id, data)

    async def send_eof(self) -> None:
        """Half-close the stream stdin (graceful EOF)."""
        await self._mux.send_eof(self.connection_id)

    async def aclose(self) -> None:
        """Close the stream (idempotent; remote close follows)."""
        async with self._close_lock:
            if self._closed_locally:
                return
            await self._mux.close(self.connection_id)
            self._closed_locally = True

    async def wait_closed(self) -> int | None:
        """Wait for the remote close; return exit code when known."""
        return await self._mux.wait_closed(self.connection_id)
