"""Process and TCP streams relayed to the backend with ACK backpressure."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import uuid
from typing import Any, Literal

import structlog
from socketio.exceptions import TimeoutError as SocketIOTimeoutError
from typing_extensions import NotRequired, TypedDict

from src.generated import realtime_runner as protocol
from src.realtime import json_object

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


def _decode_stream_data(raw: object) -> bytes:
    """Strictly validate one base64 stream input chunk (bounded raw)."""
    if not isinstance(raw, str) or not raw:
        raise ValueError("data must be non-empty base64")
    try:
        decoded = base64.b64decode(raw, validate=True)
    except Exception as exc:
        raise ValueError("invalid base64 stream data") from exc
    if not decoded or len(decoded) > STREAM_OUTPUT_CHUNK:
        raise ValueError("stream data exceeds the chunk limit")
    return decoded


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
        if isinstance(ack, dict) and ack.get("ok") is False:
            raise StreamOutputRejectedError(
                f"stream {connection_id!r} output rejected: "
                f"{ack.get('error', 'not accepted')}"
            )

    async def _close_stream_evidence(self, connection_id: str) -> CloseEvidence:
        """Report termination only when stream_close verifies it."""
        try:
            result = await self._service.streams.stream_close(connection_id)
            if result.get("closed") is True:
                return {"closed": True}
            return {"closed": False, "error": "stream termination unverified"}
        except Exception as exc:
            return {"closed": False, "error": str(exc)}

    async def _pump_stream_to_backend(
        self,
        *,
        connection_id: str,
        workspace_id: str,
    ) -> None:
        """Forward stream stdout/stderr chunks until EOF, then closed.

        Both runtime streams are pumped *concurrently* (two reader
        tasks): a stderr-only process must never block on an idle
        stdout, and vice versa.  Chunks are emitted in arrival order
        via a single bounded sender queue.  ``stream_close`` (full
        close) cancels this pump; a natural EOF instead reads the
        exit code and then removes/closes the service session — no
        entry is left in ``_streams`` and no double-cancel can race
        (the task key is popped exactly once, by whoever finishes
        first, guarded by ``done()`` checks).
        """
        task_key = f"stream:{connection_id}"
        sender_queue: asyncio.Queue[tuple[StreamName, bytes] | None] = asyncio.Queue(
            maxsize=1024
        )
        buffered = 0
        has_room = asyncio.Event()
        has_room.set()

        async def _read_loop(stream_name: StreamName) -> None:
            """Pump one runtime stream into the sender queue."""
            nonlocal buffered
            try:
                while True:
                    try:
                        chunk = await self._service.streams.stream_read_once(
                            connection_id, stream_name, STREAM_READ_CHUNK
                        )
                    except ValueError:
                        # Session gone (full close raced us): stop.
                        break
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.exception(
                            "stream_read_failed",
                            connection_id=connection_id,
                            stream=stream_name,
                        )
                        break
                    if not chunk:
                        break
                    while buffered >= STREAM_SENDER_BYTES:
                        has_room.clear()
                        await has_room.wait()
                    await sender_queue.put((stream_name, bytes(chunk)))
                    buffered += len(chunk)
            finally:
                # EOF marker per reader; retry briefly if the sender
                # queue is momentarily full (sender is alive and
                # draining in the success path). Never block forever:
                # on cancel/timeout the outer handler tears down.
                for _ in range(100):
                    try:
                        sender_queue.put_nowait(None)
                        break
                    except asyncio.QueueFull:
                        await asyncio.sleep(0.01)

        async def _sender_loop() -> None:
            """Emit queued chunks with ACK/backpressure; EOF after both.

            Same-stream chunks that queued up behind a pending ACK
            leave as one emit of at most ``STREAM_OUTPUT_CHUNK`` bytes,
            so a burst of small reads costs one backend round trip
            instead of one per read. Nothing waits to batch, and arrival
            order across stdout/stderr is preserved.
            """
            nonlocal buffered
            eofs = 0
            held: tuple[StreamName, bytes] | None = None
            while held is not None or eofs < 2:
                item = held if held is not None else await sender_queue.get()
                held = None
                if item is None:
                    eofs += 1
                    continue
                stream_name, payload = item
                parts = [payload]
                size = len(payload)
                while size < STREAM_OUTPUT_CHUNK:
                    try:
                        queued = sender_queue.get_nowait()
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
                buffered -= size
                if buffered < STREAM_SENDER_BYTES:
                    has_room.set()
                await self._emit_stream_output(
                    connection_id=connection_id,
                    workspace_id=workspace_id,
                    stream=stream_name,
                    payload_b64=base64.b64encode(b"".join(parts)).decode("ascii"),
                )

        readers: list[asyncio.Task] = []
        sender: asyncio.Task | None = None
        try:
            readers = [
                asyncio.create_task(_read_loop("stdout")),
                asyncio.create_task(_read_loop("stderr")),
            ]
            sender = asyncio.create_task(_sender_loop())
            # Wait until both readers hit EOF AND the sender drained.
            await asyncio.gather(*readers)
            await sender
            exit_code: int | None = None
            try:
                exit_code = await self._service.streams.stream_wait(connection_id)
            except ValueError:
                exit_code = None
            except Exception:
                logger.exception("stream_wait_failed", connection_id=connection_id)
            # Natural EOF: remove + close the service session now
            # that the exit code is known.  Pop the task key first
            # so a concurrent full close cannot double-cancel.
            self._running_tasks.pop(task_key, None)
            close_evidence = await self._close_stream_evidence(connection_id)
            closed: protocol.StreamClosed = {
                "connection_id": connection_id,
                "workspace_id": workspace_id,
                **close_evidence,
            }
            if exit_code is not None:
                closed["exit_code"] = int(exit_code)
            await self._emit(protocol.WORKSPACE_STREAM_CLOSED, closed)
        except asyncio.CancelledError:
            # Our own teardown (full close / disconnect / shutdown):
            # report only verified cleanup evidence, then re-raise
            # so task bookkeeping stays correct.
            for reader in readers:
                if not reader.done():
                    reader.cancel()
            if sender is not None and not sender.done():
                sender.cancel()
            with contextlib.suppress(Exception):
                await asyncio.gather(*readers, return_exceptions=True)
            with contextlib.suppress(Exception):
                if sender is not None:
                    await sender
            close_evidence = await self._close_stream_evidence(connection_id)
            with contextlib.suppress(Exception):
                await self._emit(
                    protocol.WORKSPACE_STREAM_CLOSED,
                    {
                        "connection_id": connection_id,
                        "workspace_id": workspace_id,
                        **close_evidence,
                    },
                )
            raise
        except TimeoutError:
            # A genuine ACK timeout from _emit_stream_output: close
            # the stream and report it so the backend can correlate
            # the failed stream.
            for reader in readers:
                if not reader.done():
                    reader.cancel()
            if sender is not None and not sender.done():
                sender.cancel()
            with contextlib.suppress(Exception):
                await asyncio.gather(*readers, return_exceptions=True)
            with contextlib.suppress(Exception):
                if sender is not None:
                    await sender
            close_evidence = await self._close_stream_evidence(connection_id)
            with contextlib.suppress(Exception):
                await self._emit(
                    protocol.WORKSPACE_STREAM_CLOSED,
                    {
                        "connection_id": connection_id,
                        "workspace_id": workspace_id,
                        **close_evidence,
                        "error": "stream output ACK timed out",
                    },
                )
            raise
        except Exception as exc:
            for reader in readers:
                if not reader.done():
                    reader.cancel()
            if sender is not None and not sender.done():
                sender.cancel()
            with contextlib.suppress(Exception):
                await asyncio.gather(*readers, return_exceptions=True)
            with contextlib.suppress(Exception):
                if sender is not None:
                    await sender
            close_evidence = await self._close_stream_evidence(connection_id)
            with contextlib.suppress(Exception):
                await self._emit(
                    protocol.WORKSPACE_STREAM_CLOSED,
                    {
                        "connection_id": connection_id,
                        "workspace_id": workspace_id,
                        **close_evidence,
                        "error": str(exc),
                    },
                )
            logger.exception("stream_pump_failed", connection_id=connection_id)
        finally:
            for reader in readers:
                if not reader.done():
                    reader.cancel()
            if sender is not None and not sender.done():
                sender.cancel()
            self._running_tasks.pop(task_key, None)

    def _register_stream_handlers(self) -> None:
        """Register process and TCP stream events."""

        @self._on(protocol.WORKSPACE_STREAM_START)
        async def on_workspace_stream_start(data: object) -> dict[str, Any]:
            ws_echo, conn_echo = _stream_echo(data)
            raw = json_object(data) or {}
            kind = raw.get("kind", "")
            try:
                workspace_id = uuid.UUID(ws_echo)
                if not isinstance(conn_echo, str) or not conn_echo.strip():
                    raise ValueError("connection_id must not be empty")
                task_key = f"stream:{conn_echo}"
                existing = self._running_tasks.get(task_key)
                if existing is not None and not existing.done():
                    raise ValueError(f"Duplicate connection_id: {conn_echo!r}")
                if kind == "process":
                    await self._service.streams.stream_start_process(
                        workspace_id,
                        conn_echo,
                        raw.get("command", []),
                        workdir=raw.get("workdir", "/workspace"),
                        env=raw.get("env", {}),
                        **(
                            {"owner": raw["owner"]}
                            if raw.get("owner") is not None
                            else {}
                        ),
                        **(
                            {"process_profile": raw["process_profile"]}
                            if "process_profile" in raw
                            else {}
                        ),
                    )
                elif kind == "tcp":
                    await self._service.streams.stream_start_tcp(
                        workspace_id,
                        conn_echo,
                        raw.get("host", ""),
                        raw.get("port", 0),
                        tls=bool(raw.get("tls", False)),
                        server_hostname=raw.get("server_hostname"),
                    )
                else:
                    raise ValueError(
                        f"unknown stream kind: {kind!r} (expected 'process' or 'tcp')"
                    )
                pump = asyncio.create_task(
                    self._pump_stream_to_backend(
                        connection_id=conn_echo,
                        workspace_id=str(workspace_id),
                    )
                )
                self._running_tasks[task_key] = pump
                return {
                    "ok": True,
                    "connection_id": conn_echo,
                    "workspace_id": str(workspace_id),
                }
            except Exception as exc:
                logger.warning(
                    "stream_start_rejected",
                    connection_id=conn_echo,
                    error=str(exc),
                )
                return {
                    "ok": False,
                    "connection_id": conn_echo,
                    "workspace_id": ws_echo,
                    "error": str(exc),
                }

        @self._on(protocol.WORKSPACE_STREAM_INPUT)
        async def on_workspace_stream_input(data: object) -> dict[str, Any]:
            ws_echo, conn_echo = _stream_echo(data)
            raw = json_object(data) or {}
            try:
                workspace_id = uuid.UUID(ws_echo)
                session = self._service.streams.get_stream(conn_echo)
                if session.workspace_id != workspace_id:
                    raise ValueError("workspace mismatch for stream")
                decoded = _decode_stream_data(raw.get("data", ""))
                await self._service.streams.stream_write(conn_echo, decoded)
                return {
                    "ok": True,
                    "connection_id": conn_echo,
                    "workspace_id": str(workspace_id),
                }
            except Exception as exc:
                logger.warning(
                    "stream_input_rejected",
                    connection_id=conn_echo,
                    error=str(exc),
                )
                return {
                    "ok": False,
                    "connection_id": conn_echo,
                    "workspace_id": ws_echo,
                    "error": str(exc),
                }

        @self._on(protocol.WORKSPACE_STREAM_CLOSE)
        async def on_workspace_stream_close(data: object) -> dict[str, Any]:
            ws_echo, conn_echo = _stream_echo(data)
            raw = json_object(data) or {}

            try:
                workspace_id = uuid.UUID(ws_echo)
                if conn_echo:
                    try:
                        session = self._service.streams.get_stream(conn_echo)
                    except ValueError:
                        session = None
                    if session is None:
                        reader = getattr(self._service.streams, "stream_record", None)
                        record = await reader(conn_echo) if reader else None
                        if record and record["workspace_id"] != str(workspace_id):
                            raise ValueError("workspace mismatch for stream")
                    if session is not None and (session.workspace_id != workspace_id):
                        raise ValueError("workspace mismatch for stream")
                if raw.get("eof") and conn_echo:
                    # Half-close: deliver stdin EOF but NEVER cancel the
                    # output pump — the process reply still follows.
                    await self._service.streams.stream_write_eof(conn_echo)
                    return {
                        "ok": True,
                        "connection_id": conn_echo,
                        "workspace_id": str(workspace_id),
                        "eof": True,
                        "closed": False,
                    }
                # Full close: stop the pump exactly once (guard against
                # a concurrently finishing natural-EOF pump), then kill
                # the process tree.
                task = self._running_tasks.pop(f"stream:{conn_echo}", None)
                if task is not None and not task.done():
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
                result = await self._service.streams.stream_close(conn_echo)
                return {
                    "ok": True,
                    "connection_id": conn_echo,
                    "workspace_id": str(workspace_id),
                    "closed": result.get("closed") is True,
                }
            except Exception as exc:
                logger.warning(
                    "stream_close_rejected",
                    connection_id=conn_echo,
                    error=str(exc),
                )
                return {
                    "ok": False,
                    "connection_id": conn_echo,
                    "workspace_id": ws_echo,
                    "closed": False,
                    "error": str(exc),
                }
