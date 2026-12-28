"""Process and TCP streams relayed to the backend until both ends know the end."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import uuid
from collections.abc import Callable, Coroutine
from typing import Any

import structlog
from typing_extensions import NotRequired, TypedDict

from src.generated import realtime_runner as protocol
from src.realtime import json_object
from src.runtime.managed_process import ProcessOutput
from src.services.sessions.streams.session import (
    STREAM_SETTLE_TIMEOUT,
    StreamEnd,
    StreamEndedError,
    StreamSession,
)

from .connection import Connection
from .stream_relay import STREAM_OUTPUT_CHUNK, OutputRelay, StreamName

logger = structlog.get_logger(__name__)

#: Raw bytes per guest read.
STREAM_READ_CHUNK = 256 * 1024
#: Seconds without an owner: as long as the lease of an owner lasts. A stream that
#: never had one waits so long for a backend that is away; and so long a backend that
#: is there is told of an end that nobody takes, for the process that waited is gone.
_UNOWNED_PATIENCE = 420.0


class CloseEvidence(TypedDict):
    """Whether ``stream_close`` verified termination (``workspace:stream_closed``)."""

    closed: bool
    error: NotRequired[str]


class _UnwantedStreamError(Exception):
    """Nobody at the backend takes the output of the stream any more."""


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
    """Answer a refused stream control call with the request's own echo.

    ``closed`` tells the backend that repeating the call is no use.
    """
    refused: protocol.StreamControlAck = {
        "ok": False,
        "connection_id": connection_id,
        "workspace_id": workspace_echo,
        "error": str(error),
    }
    if isinstance(error, StreamEndedError):
        refused["closed"] = True
    return refused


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


class StreamHandlers(Connection):
    """Start streams, forward their output and deliver stdin and close."""

    async def _adopt_streams(self) -> None:
        """Go on with the streams of the runner's last process."""
        adopted = await self._service.streams.adopt_streams()
        for session in adopted.sessions:
            self._follow_stream(session)
        for end in adopted.ends:
            self._start_stream_task(
                end.connection_id, self._report_stream_end(end, managed=True)
            )
        logger.info(
            "streams_recovered", live=len(adopted.sessions), ended=len(adopted.ends)
        )

    def _start_stream_task(
        self, connection_id: str, work: Coroutine[Any, Any, None]
    ) -> None:
        """Run what a stream still has to tell the backend."""
        key = f"stream:{connection_id}"
        task = asyncio.create_task(work)
        self._running_tasks[key] = task

        def finished(ended: asyncio.Task[None]) -> None:
            if self._running_tasks.get(key) is ended:
                del self._running_tasks[key]

        task.add_done_callback(finished)

    def _has_stream_task(self, connection_id: str) -> bool:
        """Whether the backend still hears of the stream."""
        task = self._running_tasks.get(f"stream:{connection_id}")
        return task is not None and not task.done()

    def _follow_stream(self, session: StreamSession) -> None:
        """Relay the output of a stream, once."""
        if not self._leaving and not self._has_stream_task(session.connection_id):
            self._start_stream_task(session.connection_id, self._pump_stream(session))

    async def _pump_stream(self, session: StreamSession) -> None:
        """Relay a stream to the backend, then its end.

        A full close cancels this: its answer carries the close evidence, the
        only answer the backend's RunnerStreamMux.close reads.
        """
        try:
            end = await self._relay_stream(session)
            if end is not None:
                await self._service.streams.record_end(session, end)
                await self._report_stream_end(end, managed=session.owner is not None)
        except Exception:
            logger.exception("stream_pump_failed", connection_id=session.connection_id)

    async def _relay_stream(self, session: StreamSession) -> StreamEnd | None:
        """Relay the output; return how it ended unless nobody wants to know."""
        await session.spawn_settled.wait()
        connection_id, workspace_id = session.connection_id, session.workspace_id
        if session.handle is None:
            if session.lost is None:
                return None
            return StreamEnd(connection_id, workspace_id, error=session.lost)
        streams = self._service.streams

        async def read(stream: StreamName) -> ProcessOutput:
            return await streams.stream_output(connection_id, stream, STREAM_READ_CHUNK)

        async def send(stream: StreamName, output: ProcessOutput) -> None:
            await self._send_stream_output(session, stream, output)
            streams.stream_ack(
                connection_id, stream, output.position + len(output.data)
            )

        try:
            await OutputRelay(read, send).run()
            exit_code = await streams.stream_wait(connection_id)
        except _UnwantedStreamError:
            await self._close_stream_evidence(connection_id)
            return None
        except Exception as exc:
            if session.closed:
                error = "The runner closed the stream"
            else:
                logger.exception("stream_relay_failed", connection_id=connection_id)
                error = str(exc)
            return StreamEnd(connection_id, workspace_id, error=error)
        lost = session.owner is not None and exit_code is None
        return StreamEnd(
            connection_id,
            workspace_id,
            exit_code,
            "The process ended without a result" if lost else None,
        )

    def _patience(self, session: StreamSession) -> Callable[[], bool]:
        """Return whether a stream still waits for a backend that is away."""
        if session.owner is not None:
            return lambda: not session.closed  # Its lease ends it.
        loop = asyncio.get_running_loop()
        until = loop.time() + _UNOWNED_PATIENCE
        return lambda: not session.closed and loop.time() < until

    async def _send_stream_output(
        self, session: StreamSession, stream: StreamName, output: ProcessOutput
    ) -> None:
        """Have the backend take one chunk, however often that needs sending."""
        encoded = base64.b64encode(output.data).decode("ascii")
        answer = await self._call_until_settled(
            protocol.WORKSPACE_STREAM_OUTPUT,
            {
                "connection_id": session.connection_id,
                "workspace_id": str(session.workspace_id),
                "stream": stream,
                "data": encoded,
                "position": output.position,
            },
            self._patience(session),
        )
        if answer is None and session.closed:
            raise StreamEndedError("The stream was closed")
        if answer is None or answer.get("ok") is not True:
            logger.info(
                "stream_output_unwanted",
                connection_id=session.connection_id,
                error=None if answer is None else str(answer.get("error"))[:200],
            )
            raise _UnwantedStreamError

    async def _report_stream_end(self, end: StreamEnd, *, managed: bool) -> None:
        """Close an ended stream and tell the backend until it knows.

        One that is away hears of a *managed* one whenever it comes back.
        """
        notice: protocol.StreamClosed = {
            "connection_id": end.connection_id,
            "workspace_id": str(end.workspace_id),
            **await self._close_stream_evidence(end.connection_id),
        }
        if end.exit_code is not None:
            notice["exit_code"] = end.exit_code
        if end.error is not None:
            notice["error"] = end.error
        loop = asyncio.get_running_loop()
        began = loop.time()

        def wanted() -> bool:
            if not managed:
                return loop.time() < began + _UNOWNED_PATIENCE
            told_since = max(began, self._connected_at)
            away = not self.reachability.connected
            return away or loop.time() < told_since + _UNOWNED_PATIENCE

        await self._call_until_settled(protocol.WORKSPACE_STREAM_CLOSED, notice, wanted)
        await self._service.streams.end_delivered(end.connection_id)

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

    def _register_stream_handlers(self) -> None:
        """Register process and TCP stream events."""
        self._on_repeated_call(
            protocol.WORKSPACE_STREAM_START, self._on_stream_start, _stream_off_contract
        )
        self._on_repeated_call(
            protocol.WORKSPACE_STREAM_INPUT, self._on_stream_input, _stream_off_contract
        )
        self._on_repeated_call(
            protocol.WORKSPACE_STREAM_CLOSE,
            self._on_stream_close,
            _stream_close_off_contract,
        )

    async def _on_stream_start(
        self, data: protocol.StreamStart
    ) -> protocol.StreamControlAck:
        ws_echo, conn_echo = data["workspace_id"], data["connection_id"]
        # A repeat waits for the first start and gets the same stream.
        starting = self._stream_starts.setdefault(conn_echo, asyncio.Lock())
        try:
            workspace_id = uuid.UUID(ws_echo)
            if not conn_echo.strip():
                raise ValueError("connection_id must not be empty")
            async with starting:
                session = await self._service.streams.stream_resume(
                    workspace_id, conn_echo, data.get("owner")
                )
                resumed = session is not None
                if session is None:
                    session = await self._start_stream(workspace_id, conn_echo, data)
                if not session.closed:
                    self._follow_stream(session)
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
        if resumed:
            ack["resumed"] = True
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
            session = self._service.streams.find_stream(conn_echo)
            if session is not None and session.workspace_id != workspace_id:
                raise StreamEndedError("workspace mismatch for stream")
            sequence = data.get("sequence")
            if data["data"] or sequence is not None:
                await self._service.streams.stream_write(
                    conn_echo, _decode_stream_data(data["data"]), sequence
                )
            else:
                await self._confirm_stream(conn_echo, session)
        except Exception as exc:
            logger.warning(
                "stream_input_rejected",
                connection_id=conn_echo,
                error=str(exc),
                exc_info=True,
            )
            return _stream_refused(ws_echo, conn_echo, exc)
        return _stream_accepted(workspace_id, conn_echo)

    async def _confirm_stream(
        self, connection_id: str, session: StreamSession | None
    ) -> None:
        """Tell whether a stream goes on, or its end is still to come.

        The backend asks once it meets another process of the runner.
        """
        if session is not None:
            # An unreachable guest: whatever comes of it will be reported.
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(
                    session.spawn_settled.wait(), STREAM_SETTLE_TIMEOUT
                )
            if self._service.streams.find_stream(connection_id) is session:
                session.confirmed = True
                return
        if session is not None or not self._has_stream_task(connection_id):
            raise StreamEndedError(f"Unknown stream: {connection_id!r}")

    async def _check_stream_workspace(
        self, connection_id: str, workspace_id: uuid.UUID
    ) -> None:
        """Refuse to close a live or recorded stream of another workspace."""
        streams = self._service.streams
        session = streams.find_stream(connection_id)
        if session is not None:
            owner = str(session.workspace_id)
        else:
            record = await streams.stream_record(connection_id)
            owner = str(workspace_id) if record is None else record["workspace_id"]
        if owner != str(workspace_id):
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
            refused.setdefault("closed", False)
            return refused
        ack = _stream_accepted(workspace_id, conn_echo)
        ack["closed"] = closed
        return ack

    async def _close_stream(self, connection_id: str) -> bool:
        """Stop the pump exactly once, then kill the process tree.

        The guard against a concurrently finishing natural-EOF pump is the
        ``done()`` check on the popped task.
        """
        starting = self._stream_starts.get(connection_id)
        if starting and self._service.streams.find_stream(connection_id) is None:
            # Its start is still being prepared: only then there is what to close.
            async with starting:
                pass
        task = self._running_tasks.pop(f"stream:{connection_id}", None)
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        result = await self._service.streams.stream_close(connection_id)
        await self._service.streams.end_delivered(connection_id)
        return result.get("closed") is True
