"""Process and TCP streams relayed to the backend with ACK backpressure."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Literal

import structlog
from socketio.exceptions import TimeoutError as SocketIOTimeoutError
from typing_extensions import NotRequired, TypedDict

from src.generated import realtime_runner as protocol
from src.realtime import json_object
from src.services.sessions.streams.session import StreamSession

from .connection import Connection

logger = structlog.get_logger(__name__)

#: Most raw bytes one workspace:stream_output or stream_input carries.
#: Every output chunk waits for its ACK, so file transfers need large
#: chunks; reads queued behind a pending ACK are coalesced up to it.
STREAM_OUTPUT_CHUNK = 1024 * 1024
#: Raw bytes per guest read, and the most one stream buffers behind a
#: pending ACK before backpressure reaches the guest process.
STREAM_READ_CHUNK = 256 * 1024
STREAM_SENDER_BYTES = 4 * 1024 * 1024
#: ACK timeout for one workspace:stream_output event.
STREAM_OUTPUT_ACK_TIMEOUT = 15.0
#: The output stream a ``workspace:stream_output`` chunk belongs to.
StreamName = Literal["stdout", "stderr"]


class CloseEvidence(TypedDict):
    """Whether ``stream_close`` verified termination (``workspace:stream_closed``)."""

    closed: bool
    error: NotRequired[str]


class StreamOutputRejectedError(RuntimeError):
    """Raised when the backend NACKs a stream output chunk."""


def _stream_echo(
    data: object,
) -> tuple[str, str]:
    """Return best-effort ``(workspace_id, connection_id)`` echo."""
    raw = json_object(data) or {}
    ws = raw.get("workspace_id", "")
    conn = raw.get("connection_id", "")
    return (
        ws if isinstance(ws, str) else "",
        conn if isinstance(conn, str) else "",
    )


def _stream_accepted(
    workspace_id: uuid.UUID, connection_id: str
) -> protocol.StreamControlAck:
    """Answer a stream control call that took effect."""
    return {
        "ok": True,
        "connection_id": connection_id,
        "workspace_id": str(workspace_id),
    }


def _stream_refused(
    workspace_echo: str, connection_id: str, error: Exception
) -> protocol.StreamControlAck:
    """Answer a refused stream control call with the request's own echo."""
    return {
        "ok": False,
        "connection_id": connection_id,
        "workspace_id": workspace_echo,
        "error": str(error),
    }


def _stream_off_contract(data: object, error: str) -> protocol.StreamControlAck:
    """Refuse a stream control call whose payload is off the contract."""
    workspace_echo, connection_id = _stream_echo(data)
    return {
        "ok": False,
        "connection_id": connection_id,
        "workspace_id": workspace_echo,
        "error": error,
    }


def _stream_close_off_contract(data: object, error: str) -> protocol.StreamControlAck:
    """Refuse an off-contract close: nothing was closed."""
    refused = _stream_off_contract(data, error)
    refused["closed"] = False
    return refused


def _decode_stream_data(raw: str) -> bytes:
    """Strictly validate one base64 stream input chunk (bounded raw)."""
    if not raw:
        raise ValueError("data must be non-empty base64")
    try:
        decoded = base64.b64decode(raw, validate=True)
    except ValueError as exc:  # binascii.Error
        raise ValueError("invalid base64 stream data") from exc
    if not decoded or len(decoded) > STREAM_OUTPUT_CHUNK:
        raise ValueError("stream data exceeds the chunk limit")
    return decoded


class _OutputRelay:
    """Relay a stream's stdout and stderr to the backend until both end.

    Both runtime streams are pumped *concurrently* (two reader tasks): a
    stderr-only process must never block on an idle stdout, and vice versa.
    Chunks leave in arrival order via a single bounded sender queue.
    """

    def __init__(
        self,
        connection_id: str,
        read: Callable[[StreamName], Awaitable[bytes]],
        send: Callable[[StreamName, bytes], Awaitable[None]],
    ) -> None:
        self._connection_id = connection_id
        self._read = read
        self._send = send
        self._queue: asyncio.Queue[tuple[StreamName, bytes] | None] = asyncio.Queue(
            maxsize=1024
        )
        self._buffered = 0
        self._has_room = asyncio.Event()
        self._has_room.set()
        self._readers: list[asyncio.Task[None]] = []
        self._sender: asyncio.Task[None] | None = None

    async def run(self) -> None:
        """Relay until both readers hit EOF and the sender drained."""
        self._readers = [
            asyncio.create_task(self._read_loop("stdout")),
            asyncio.create_task(self._read_loop("stderr")),
        ]
        self._sender = asyncio.create_task(self._send_loop())
        await asyncio.gather(*self._readers)
        await self._sender

    def cancel(self) -> None:
        """Cancel the readers and the sender that are still running."""
        for task in (*self._readers, self._sender):
            if task is not None and not task.done():
                task.cancel()

    async def stop(self) -> None:
        """Cancel the relay and wait for its readers and sender to finish.

        A cancelled sender re-raises its cancellation, as awaiting it did
        before the relay was a class.
        """
        self.cancel()
        with contextlib.suppress(Exception):
            await asyncio.gather(*self._readers, return_exceptions=True)
        with contextlib.suppress(Exception):
            if self._sender is not None:
                await self._sender

    async def _read_chunk(self, stream_name: StreamName) -> bytes:
        """Read one chunk; ``b""`` once the stream ended or cannot be read."""
        try:
            return await self._read(stream_name)
        except ValueError:
            # Session gone (full close raced us): stop.
            return b""
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "stream_read_failed",
                connection_id=self._connection_id,
                stream=stream_name,
            )
            return b""

    async def _read_loop(self, stream_name: StreamName) -> None:
        """Pump one runtime stream into the sender queue."""
        try:
            while chunk := await self._read_chunk(stream_name):
                while self._buffered >= STREAM_SENDER_BYTES:
                    self._has_room.clear()
                    await self._has_room.wait()
                await self._queue.put((stream_name, bytes(chunk)))
                self._buffered += len(chunk)
        finally:
            await self._put_eof()

    async def _put_eof(self) -> None:
        """Queue one reader's EOF marker.

        Retry briefly if the sender queue is momentarily full (the sender is
        alive and draining in the success path). Never block forever: on
        cancel/timeout the outer handler tears down.
        """
        for _ in range(100):
            if not self._queue.full():
                self._queue.put_nowait(None)
                return
            await asyncio.sleep(0.01)

    async def _send_loop(self) -> None:
        """Send queued chunks with ACK/backpressure; end after both EOFs.

        Same-stream chunks that queued up behind a pending ACK leave as one
        send of at most ``STREAM_OUTPUT_CHUNK`` bytes, so a burst of small
        reads costs one backend round trip instead of one per read. Nothing
        waits to batch, and arrival order across stdout/stderr is preserved.
        """
        eofs = 0
        held: tuple[StreamName, bytes] | None = None
        while held is not None or eofs < 2:
            item = held if held is not None else await self._queue.get()
            held = None
            if item is None:
                eofs += 1
                continue
            stream_name, payload = item
            parts = [payload]
            size = len(payload)
            while size < STREAM_OUTPUT_CHUNK:
                try:
                    queued = self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if queued is None:
                    eofs += 1
                elif (
                    queued[0] == stream_name
                    and size + len(queued[1]) <= STREAM_OUTPUT_CHUNK
                ):
                    parts.append(queued[1])
                    size += len(queued[1])
                else:
                    held = queued
                    break
            self._buffered -= size
            if self._buffered < STREAM_SENDER_BYTES:
                self._has_room.set()
            await self._send(stream_name, b"".join(parts))


class StreamHandlers(Connection):
    """Start streams, forward their output and deliver stdin and close."""

    async def _emit_stream_output(
        self,
        *,
        connection_id: str,
        workspace_id: str,
        stream: StreamName,
        payload_b64: str,
    ) -> None:
        """Emit one stream output chunk via ACK/backpressure.

        Uses ``sio.call`` so the backend ACKs every chunk; an ACK
        timeout fails the stream (cleanup) instead of buffering
        unbounded fire-and-forget output.
        """
        try:
            ack = await self._call_backend(
                protocol.WORKSPACE_STREAM_OUTPUT,
                {
                    "connection_id": connection_id,
                    "workspace_id": workspace_id,
                    "stream": stream,
                    "data": payload_b64,
                },
                ack_timeout=STREAM_OUTPUT_ACK_TIMEOUT,
            )
        except SocketIOTimeoutError as exc:
            raise TimeoutError("workspace:stream_output ACK timed out") from exc
        # Backend ACKs every chunk with {ok: bool}: a negative ACK
        # (unknown/mismatch/invalid/closed stream) closes the runner
        # side instead of retrying forever.
        reply = json_object(ack)
        if reply is not None and reply.get("ok") is False:
            raise StreamOutputRejectedError(
                f"stream {connection_id!r} output rejected: "
                f"{reply.get('error', 'not accepted')}"
            )

    async def _close_stream_evidence(self, connection_id: str) -> CloseEvidence:
        """Report termination only when stream_close verifies it."""
        try:
            result = await self._service.streams.stream_close(connection_id)
        except Exception as exc:
            logger.warning(
                "stream_close_unverified", connection_id=connection_id, exc_info=True
            )
            return {"closed": False, "error": str(exc)}
        if result.get("closed") is True:
            return {"closed": True}
        return {"closed": False, "error": "stream termination unverified"}

    async def _pump_stream_to_backend(
        self,
        *,
        connection_id: str,
        workspace_id: str,
    ) -> None:
        """Forward stream stdout/stderr chunks until EOF, then closed.

        ``stream_close`` (full close) cancels this pump; a natural EOF
        instead reads the exit code and then removes/closes the service
        session: no entry is left in ``_streams`` and no double-cancel can
        race (the task key is popped exactly once, by whoever finishes
        first, guarded by ``done()`` checks).
        """
        task_key = f"stream:{connection_id}"

        async def read(stream_name: StreamName) -> bytes:
            return await self._service.streams.stream_read_once(
                connection_id, stream_name, STREAM_READ_CHUNK
            )

        async def send(stream_name: StreamName, payload: bytes) -> None:
            await self._emit_stream_output(
                connection_id=connection_id,
                workspace_id=workspace_id,
                stream=stream_name,
                payload_b64=base64.b64encode(payload).decode("ascii"),
            )

        relay = _OutputRelay(connection_id, read, send)
        try:
            await relay.run()
            exit_code = await self._stream_exit_code(connection_id)
            # Natural EOF: remove + close the service session now
            # that the exit code is known.  Pop the task key first
            # so a concurrent full close cannot double-cancel.
            self._running_tasks.pop(task_key, None)
            closed: protocol.StreamClosed = {
                "connection_id": connection_id,
                "workspace_id": workspace_id,
                **await self._close_stream_evidence(connection_id),
            }
            if exit_code is not None:
                closed["exit_code"] = int(exit_code)
            await self._emit(protocol.WORKSPACE_STREAM_CLOSED, closed)
        except asyncio.CancelledError:
            # A full close (``_close_stream``) or shutdown cancelled us: the
            # closer closes the stream, and the workspace:stream_close ACK
            # carries the close evidence, the only answer the backend's
            # RunnerStreamMux.close reads. No workspace:stream_closed here;
            # closing here too would make that ACK report an unmanaged
            # stream as unverified.
            with contextlib.suppress(asyncio.CancelledError):
                await relay.stop()
            raise
        except TimeoutError:
            # A genuine ACK timeout from _emit_stream_output: close
            # the stream and report it so the backend can correlate
            # the failed stream.
            await self._abort_stream(
                relay, connection_id, workspace_id, "stream output ACK timed out"
            )
            raise
        except Exception as exc:
            await self._abort_stream(relay, connection_id, workspace_id, str(exc))
            logger.exception("stream_pump_failed", connection_id=connection_id)
        finally:
            relay.cancel()
            self._running_tasks.pop(task_key, None)

    async def _stream_exit_code(self, connection_id: str) -> int | None:
        """Return the exit code of a finished stream process, if known."""
        try:
            return await self._service.streams.stream_wait(connection_id)
        except ValueError:
            return None
        except Exception:
            logger.exception("stream_wait_failed", connection_id=connection_id)
            return None

    async def _abort_stream(
        self,
        relay: _OutputRelay,
        connection_id: str,
        workspace_id: str,
        error: str | None = None,
    ) -> None:
        """Stop the relay, close the stream and report the close evidence."""
        await relay.stop()
        closed: protocol.StreamClosed = {
            "connection_id": connection_id,
            "workspace_id": workspace_id,
            **await self._close_stream_evidence(connection_id),
        }
        if error is not None:
            closed["error"] = error
        try:
            await self._emit(protocol.WORKSPACE_STREAM_CLOSED, closed)
        except Exception:
            logger.warning(
                "stream_closed_report_failed",
                connection_id=connection_id,
                exc_info=True,
            )

    def _register_stream_handlers(self) -> None:
        """Register process and TCP stream events."""
        self._on_call(
            protocol.WORKSPACE_STREAM_START, self._on_stream_start, _stream_off_contract
        )
        self._on_call(
            protocol.WORKSPACE_STREAM_INPUT, self._on_stream_input, _stream_off_contract
        )
        self._on_call(
            protocol.WORKSPACE_STREAM_CLOSE,
            self._on_stream_close,
            _stream_close_off_contract,
        )

    async def _on_stream_start(
        self, data: protocol.StreamStart
    ) -> protocol.StreamControlAck:
        ws_echo, conn_echo = data["workspace_id"], data["connection_id"]
        try:
            workspace_id = uuid.UUID(ws_echo)
            if not conn_echo.strip():
                raise ValueError("connection_id must not be empty")
            task_key = f"stream:{conn_echo}"
            existing = self._running_tasks.get(task_key)
            if existing is not None and not existing.done():
                raise ValueError(f"Duplicate connection_id: {conn_echo!r}")
            session = await self._start_stream(workspace_id, conn_echo, data)
            pump = asyncio.create_task(
                self._pump_stream_to_backend(
                    connection_id=conn_echo,
                    workspace_id=str(workspace_id),
                )
            )
            self._running_tasks[task_key] = pump
        except Exception as exc:
            logger.warning(
                "stream_start_rejected",
                connection_id=conn_echo,
                error=str(exc),
                exc_info=True,
            )
            return _stream_refused(ws_echo, conn_echo, exc)
        ack = _stream_accepted(workspace_id, conn_echo)
        ack["direct"] = session.direct
        return ack

    async def _start_stream(
        self, workspace_id: uuid.UUID, connection_id: str, start: protocol.StreamStart
    ) -> StreamSession:
        """Start the process or TCP stream the request names."""
        streams = self._service.streams
        if start["kind"] == "process":
            options: dict[str, Any] = {}
            if "owner" in start:
                options["owner"] = start["owner"]
            if "process_profile" in start:
                options["process_profile"] = start["process_profile"]
            return await streams.stream_start_process(
                workspace_id,
                connection_id,
                start.get("command", []),
                workdir=start.get("workdir", "/workspace"),
                env=start.get("env", {}),
                **options,
            )
        return await streams.stream_start_tcp(
            workspace_id,
            connection_id,
            start.get("host", ""),
            start.get("port", 0),
            tls=start.get("tls", False),
            server_hostname=start.get("server_hostname"),
        )

    async def _on_stream_input(
        self, data: protocol.StreamInput
    ) -> protocol.StreamControlAck:
        ws_echo, conn_echo = data["workspace_id"], data["connection_id"]
        try:
            workspace_id = uuid.UUID(ws_echo)
            session = self._service.streams.get_stream(conn_echo)
            if session.workspace_id != workspace_id:
                raise ValueError("workspace mismatch for stream")
            decoded = _decode_stream_data(data["data"])
            await self._service.streams.stream_write(conn_echo, decoded)
        except Exception as exc:
            logger.warning(
                "stream_input_rejected",
                connection_id=conn_echo,
                error=str(exc),
                exc_info=True,
            )
            return _stream_refused(ws_echo, conn_echo, exc)
        return _stream_accepted(workspace_id, conn_echo)

    async def _check_stream_workspace(
        self, connection_id: str, workspace_id: uuid.UUID
    ) -> None:
        """Refuse to close a live or recorded stream of another workspace."""
        try:
            session = self._service.streams.get_stream(connection_id)
        except ValueError:
            session = None
        if session is None:
            reader = getattr(self._service.streams, "stream_record", None)
            record = await reader(connection_id) if reader else None
            if record and record["workspace_id"] != str(workspace_id):
                raise ValueError("workspace mismatch for stream")
        elif session.workspace_id != workspace_id:
            raise ValueError("workspace mismatch for stream")

    async def _on_stream_close(
        self, data: protocol.StreamClose
    ) -> protocol.StreamControlAck:
        ws_echo, conn_echo = data["workspace_id"], data["connection_id"]
        try:
            workspace_id = uuid.UUID(ws_echo)
            if conn_echo:
                await self._check_stream_workspace(conn_echo, workspace_id)
            if data.get("eof") and conn_echo:
                # Half-close: deliver stdin EOF but NEVER cancel the
                # output pump: the process reply still follows.
                await self._service.streams.stream_write_eof(conn_echo)
                ack = _stream_accepted(workspace_id, conn_echo)
                ack.update(eof=True, closed=False)
                return ack
            closed = await self._close_stream(conn_echo)
        except Exception as exc:
            logger.warning(
                "stream_close_rejected",
                connection_id=conn_echo,
                error=str(exc),
                exc_info=True,
            )
            refused = _stream_refused(ws_echo, conn_echo, exc)
            refused["closed"] = False
            return refused
        ack = _stream_accepted(workspace_id, conn_echo)
        ack["closed"] = closed
        return ack

    async def _close_stream(self, connection_id: str) -> bool:
        """Stop the pump exactly once, then kill the process tree.

        The guard against a concurrently finishing natural-EOF pump is the
        ``done()`` check on the popped task.
        """
        task = self._running_tasks.pop(f"stream:{connection_id}", None)
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        result = await self._service.streams.stream_close(connection_id)
        return result.get("closed") is True
