r"""Async stdio adapter: WorkspaceByteStream -> MCP ClientSession streams.

The workspace process is opened via
:meth:`WorkspaceAccessor.open_process`; stdout bytes are newline-delimited
JSON-RPC (incremental UTF-8 decoding, 8 MiB line/buffer cap). A single
corrupt *line* (invalid JSON) is delivered to the MCP session as an
``Exception`` and the stream continues — newline framing stays intact,
matching the SDK's own ``stdio_client`` behaviour. Framing-level
failures (oversize line/buffer, invalid UTF-8, transport errors) fail
the server: one generic transport ``Exception`` is delivered and the
read stream then closes, so the session cannot desynchronize. No
payload, exception text, or raw line is ever logged (payloads may carry
secrets).

Outgoing :class:`SessionMessage` values are serialized with
``model_dump_json(by_alias=True, exclude_none=True) + '\n'``.

Cancellation/exit always half-closes stdin (``send_eof``), closes the
stream, and cancels the pump tasks. Stderr is surfaced only through the
runner ``on_stderr`` callback and never mixed into MCP JSON.
"""

from __future__ import annotations

import asyncio
import codecs
from collections.abc import AsyncGenerator, Awaitable
from contextlib import asynccontextmanager, suppress
from typing import Protocol, TypeAlias, runtime_checkable

import anyio
import anyio.lowlevel
import mcp.types as types
import structlog
from anyio.streams.memory import (
    MemoryObjectReceiveStream,
    MemoryObjectSendStream,
)
from mcp.shared.message import SessionMessage

from apps.harness.access.base import (
    ACCESSOR_FAILURES,
    StreamClosedError,
    WorkspaceByteStream,
)
from apps.harness.access.process_launch import ProcessStreamLaunch
from common import stream_diagnostics

logger = structlog.get_logger(__name__)

#: Max bytes for one JSON-RPC line and for the undecoded tail buffer.
MAX_STDIO_LINE_BYTES = 8 * 1024 * 1024

_STDIO_TRANSPORT_ERROR = "MCP stdio transport error (8MiB limit)"
_LINE_PARSE_ERROR = "MCP stdio line parse error"

#: What reading, writing or closing a workspace stream raises when the
#: transport fails; the session then sees one generic transport error.
_STREAM_FAILURES: tuple[type[Exception], ...] = (
    *ACCESSOR_FAILURES,
    anyio.ClosedResourceError,
    anyio.BrokenResourceError,
)

#: The SDK's ``(read, write)`` memory streams of one server session.
StdioStreams: TypeAlias = tuple[
    MemoryObjectReceiveStream[SessionMessage | Exception],
    MemoryObjectSendStream[SessionMessage],
]


class StdioStream(Protocol):
    """The workspace byte stream a stdio server speaks over."""

    async def receive(self) -> bytes:
        """Return the next stdout chunk; ``b""`` marks clean EOF."""
        ...

    async def send(self, data: bytes) -> None:
        """Write at most ``MAX_CHUNK_SIZE`` bytes to the process stdin."""
        ...

    async def send_eof(self) -> None:
        """Half-close the process stdin."""
        ...

    async def aclose(self) -> None:
        """Close the stream."""
        ...


class ProcessOpener(Protocol):
    """Opens a workspace stdio process (a :class:`WorkspaceAccessor`)."""

    def open_process(self, launch: ProcessStreamLaunch) -> Awaitable[StdioStream]:
        """Open the process described by *launch*."""
        ...


@runtime_checkable
class _StreamCounters(Protocol):
    def get_stream_diagnostics(self, connection_id: str = "") -> dict[str, object]:
        """Return secret-free lifecycle counters of one stream (or the last)."""
        ...


@runtime_checkable
class _StderrTail(Protocol):
    def get_stream_stderr_excerpt(self, connection_id: str = "") -> str:
        """Return the sanitized stderr excerpt of one stream (or the last)."""
        ...


def accessor_diagnostics(accessor: object) -> dict[str, object]:
    """Secret-free stream counters when *accessor* keeps them, else ``{}``."""
    if isinstance(accessor, _StreamCounters):
        return dict(accessor.get_stream_diagnostics())
    return {}


def accessor_stderr_excerpt(accessor: object) -> str:
    """Sanitized, bounded stderr excerpt when *accessor* keeps one, else ``""``."""
    if isinstance(accessor, _StderrTail):
        excerpt = accessor.get_stream_stderr_excerpt()
        return excerpt[: stream_diagnostics.MAX_STDERR_EXCERPT_CHARS]
    return ""


class _FramingError(Exception):
    """The stdout framing failed; *event* names the log line (no payload)."""

    def __init__(self, event: str) -> None:
        super().__init__(event)
        self.event = event


class _LineFramer:
    """Newline framing of one stdout byte stream (strict UTF-8, bounded)."""

    def __init__(self) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")("strict")
        self.tail = ""
        self._tail_bytes = 0

    def feed(self, raw: bytes) -> list[str]:
        """Return the complete, non-empty lines (stripped) that *raw* ends.

        Raises:
            _FramingError: The buffered bytes exceed the cap or are not
                valid UTF-8.
        """
        if self._tail_bytes + len(raw) > MAX_STDIO_LINE_BYTES:
            raise _FramingError("mcp_stdio_buffer_overflow")
        try:
            text = self._decoder.decode(raw, final=False)
        except UnicodeDecodeError:
            raise _FramingError("mcp_stdio_invalid_utf8") from None
        if not text:
            self._tail_bytes += len(raw)
            return []
        lines = (self.tail + text).split("\n")
        self.tail = lines.pop()
        self._tail_bytes = len(self.tail.encode("utf-8"))
        if self._tail_bytes > MAX_STDIO_LINE_BYTES:
            raise _FramingError("mcp_stdio_line_overflow")
        return [line.strip() for line in lines if line.strip()]


async def _quietly(operation: Awaitable[None]) -> None:
    """Await a best-effort close step; a failure is logged by type only."""
    try:
        await operation
    except _STREAM_FAILURES as exc:
        logger.debug("mcp_stdio_close_step_failed", error=type(exc).__name__)


class _StdioPumps:
    """Move bytes between one workspace stream and the SDK's memory streams."""

    def __init__(self, stream: StdioStream, desc: str) -> None:
        self.stream = stream
        self.desc = desc
        self._read_tx, self.read_rx = anyio.create_memory_object_stream[
            SessionMessage | Exception
        ](0)
        self.write_tx, self._write_rx = anyio.create_memory_object_stream[
            SessionMessage
        ](0)
        self._log = logger.bind(
            server=desc, connection_id=str(getattr(stream, "connection_id", ""))
        )

    async def supervise(self) -> None:
        """Own the pump task group (must run in the supervisor task)."""
        try:
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(self._read_stdout)
                task_group.start_soon(self._write_stdin)
                # Park until teardown cancels us; exiting here would
                # close the pumps while the session still uses them.
                await anyio.sleep_forever()
        finally:
            # Session readers/writers observe EOF instead of hanging on a
            # dead transport.
            self._read_tx.close()
            self.write_tx.close()

    async def close(self, supervisor: asyncio.Task[None], accessor: object) -> None:
        """Stop the pumps, log the stderr tail, close the stream."""
        supervisor.cancel()
        with suppress(asyncio.CancelledError):
            try:
                await asyncio.shield(supervisor)
            except Exception:
                # Teardown boundary: a pump bug must not mask the session's
                # own outcome; transport failures never get here.
                logger.warning(
                    "mcp_stdio_pumps_failed", server=self.desc, exc_info=True
                )
        # Exactly one structured line so a failure always carries the
        # sanitized stderr tail — this is the excerpt that answers "why did
        # the server die" (missing binary, bad flag, chrome crash). Secrets
        # never appear verbatim.
        self._log.warning(
            "mcp_stdio_stderr_excerpt", excerpt=accessor_stderr_excerpt(accessor)
        )
        await _quietly(self.stream.send_eof())
        await _quietly(self.stream.aclose())

    async def _read_stdout(self) -> None:
        try:
            async with self._read_tx:
                await self._pump_stdout()
        finally:
            await _quietly(self.stream.send_eof())

    async def _pump_stdout(self) -> None:
        """Deliver stdout lines until EOF, a closed session or a failure.

        After a framing failure the reader stops instead of draining until
        remote EOF, so a babbling server cannot spin it forever.
        """
        framer = _LineFramer()
        while True:
            chunk = await self._receive()
            if chunk is None:
                return
            if not chunk:
                await self._deliver_tail(framer.tail)
                return
            try:
                for line in framer.feed(chunk):
                    if not await self._deliver_line(line):
                        return
            except _FramingError as exc:
                logger.warning(exc.event)
                await self._fail()
                return

    async def _receive(self) -> bytes | None:
        """Return the next chunk, or None once the stream closed or failed."""
        try:
            return await self.stream.receive()
        except anyio.ClosedResourceError:
            return None
        except StreamClosedError as exc:
            # Remote stream failed (runner close, queue overflow, open
            # reject): stderr reached us only as volume before the close, so
            # log the failure cause now; the sanitized tail is attached at
            # teardown (mcp_stdio_stderr_excerpt).
            self._log.warning("mcp_stdio_stream_closed", error=str(exc))
        except _STREAM_FAILURES:
            # Transport error: fail the server without leaking its text.
            pass
        await self._fail()
        return None

    async def _deliver_tail(self, tail: str) -> None:
        """Deliver an unterminated last line at clean EOF."""
        if not tail.strip():
            return
        try:
            message = types.JSONRPCMessage.model_validate_json(tail.strip())
        except ValueError:
            logger.warning("mcp_stdio_tail_parse_failed")
            await self._send(ValueError(_LINE_PARSE_ERROR))
            return
        await self._send(SessionMessage(message))

    async def _deliver_line(self, line: str) -> bool:
        """Deliver one line; return False once the session stopped reading.

        A corrupt line is delivered as an exception and the stream stays
        open: newline framing is intact, so later frames stay in sync (the
        SDK's own ``stdio_client`` contract).

        Raises:
            _FramingError: The line exceeds the cap.
        """
        if len(line.encode("utf-8")) > MAX_STDIO_LINE_BYTES:
            raise _FramingError("mcp_stdio_line_overflow")
        try:
            message = types.JSONRPCMessage.model_validate_json(line)
        except ValueError:
            logger.warning("mcp_stdio_line_parse_failed")
            return await self._send(ValueError(_LINE_PARSE_ERROR))
        return await self._send(SessionMessage(message))

    async def _send(self, item: SessionMessage | Exception) -> bool:
        """Hand *item* to the session; return False once it is gone."""
        try:
            await self._read_tx.send(item)
        except (anyio.ClosedResourceError, anyio.BrokenResourceError):
            return False
        return True

    async def _fail(self) -> None:
        """Deliver one generic transport error (no payload details)."""
        await self._send(ValueError(_STDIO_TRANSPORT_ERROR))

    async def _write_stdin(self) -> None:
        try:
            async with self._write_rx:
                async for session_message in self._write_rx:
                    if not await self._write_frame(session_message):
                        break
        except _STREAM_FAILURES as exc:
            logger.warning("mcp_stdio_write_failed", error=type(exc).__name__)
        finally:
            await _quietly(self.stream.send_eof())

    async def _write_frame(self, session_message: SessionMessage) -> bool:
        """Write one JSON-RPC frame; return False once the stream closed.

        The workspace stream takes at most ``MAX_CHUNK_SIZE`` bytes per input
        event while MCP JSON (tool arguments, prompts) may be much larger;
        framing is byte-stream based, so the frame is split without
        inserting newlines.
        """
        payload = (
            session_message.message.model_dump_json(by_alias=True, exclude_none=True)
            + "\n"
        )
        encoded = payload.encode("utf-8")
        chunk_size = WorkspaceByteStream.MAX_CHUNK_SIZE
        try:
            for offset in range(0, len(encoded), chunk_size):
                await self.stream.send(encoded[offset : offset + chunk_size])
        except (anyio.ClosedResourceError, StreamClosedError):
            return False
        return True


@asynccontextmanager
async def workspace_stdio_client(
    accessor: ProcessOpener, launch: ProcessStreamLaunch, *, server_desc: str = ""
) -> AsyncGenerator[StdioStreams, None]:
    """Yield ``(read_stream, write_stream)`` for one workspace stdio server.

    Stderr is captured per stream (bounded to
    :data:`common.stream_diagnostics.MAX_STDERR_BUFFER_BYTES`, newest bytes win)
    for failure diagnosis — but never logged verbatim: on early EOF the caller
    sanitizes it via :func:`common.stream_diagnostics.sanitize_stderr_excerpt` first.

    The pump task group is **not** nested inside this generator's
    ``async with``: ``AsyncExitStack`` drives ``__aexit__`` via
    ``agen.athrow()`` *in the exiting task*, which runs the generator's
    ``finally`` blocks there. Exiting a task group created by a
    *different* task raises ``RuntimeError: Attempted to exit a cancel
    scope ...`` under anyio/asyncio. Instead the pumps run in a
    task group owned by a dedicated supervisor task (same task that
    entered it); teardown cancels that task and closes the memory
    streams explicitly.
    """
    stream = await accessor.open_process(launch)
    desc = server_desc or " ".join(launch.command[:1]) or "stdio-server"
    pumps = _StdioPumps(stream, desc)
    supervisor = asyncio.create_task(pumps.supervise(), name=f"mcp-stdio-pumps-{desc}")
    try:
        # Let the supervisor enter its task group before yielding, so a
        # fast failure still tears down pumps that are actually running.
        await anyio.lowlevel.checkpoint()
        yield pumps.read_rx, pumps.write_tx
    finally:
        # Shield only this generator's teardown, after the SDK session has
        # exited. The outer startup deadline may still be cancelled, so every
        # asynchronous cleanup checkpoint must be protected from level
        # cancellation.
        with anyio.CancelScope(shield=True):
            await pumps.close(supervisor, accessor)
