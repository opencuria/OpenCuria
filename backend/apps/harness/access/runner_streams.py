"""Runner byte streams: workspace process stdio and TCP over Socket.IO."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import functools
import ipaddress
import re
from collections.abc import Callable, Coroutine
from typing import Any

import structlog
from django.conf import settings

from common.correlation_ids import new_correlation_id
from common.generated import realtime_runner as runner_events
from common.runner_reply_relay import ReplyDelivery

from .base import (
    RunnerAccessorError,
    StreamClosedError,
    WorkspaceByteStream,
    sanitize_exec_workdir,
)
from .guest import GuestPlatform
from .process_launch import ProcessProfile, ProcessStreamLaunch
from .shielding import cleanup_rpc
from .stream_calls import Ack, StreamCalls, confirmed_or_closed
from .stream_guard import StreamGuard
from .stream_input import StreamWriter
from .stream_state import (
    STREAM_PACE_TIMEOUT,
    Intake,
    RunnerByteStream,
    StreamState,
)

log = structlog.get_logger(__name__)

#: Encoded characters from which a chunk is decoded off the event loop.
_LARGE_CHUNK = 64 * 1024

#: Longest a consumer waits until the runner confirmed the close of a stream.
_CLOSE_SECONDS = 60.0


_DNS_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,253}[A-Za-z0-9])?")


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def validate_workspace_host(host: str) -> str:
    """Validate a workspace-local DNS host, IP literal or localhost (fail-closed)."""
    cleaned = (host or "").strip()
    if not cleaned or len(cleaned) > 255 or "\x00" in cleaned or "\n" in cleaned:
        raise ValueError(f"Invalid host: {host!r}")
    if cleaned in ("localhost", "127.0.0.1", "::1") or _is_ip_literal(cleaned):
        return cleaned
    if not _DNS_HOST.fullmatch(cleaned):
        raise ValueError(f"Invalid host: {host!r}")
    return cleaned


def _validate_tcp_port(port: int) -> int:
    """Validate a workspace-local TCP port (1..65535)."""
    if isinstance(port, bool) or not 1 <= port <= 65535:
        raise ValueError(f"Invalid port: {port!r}")
    return port


def _decode(data: str) -> bytes | None:
    """Return the bytes of an output chunk, ``None`` when it is invalid."""
    try:
        chunk = base64.b64decode("".join(data.split()), validate=True)
    except binascii.Error:
        return None
    return chunk if len(chunk) <= WorkspaceByteStream.MAX_CHUNK_SIZE else None


#: Runner -> backend stream events route by connection_id instead of
#: request_id (connection ids are globally unique per backend process).
_STREAMS_BY_CONNECTION: dict[str, RunnerStreamMux] = {}


async def route_stream_output(data: dict[str, Any]) -> ReplyDelivery:
    """Deliver a ``workspace:stream_output`` chunk of this process's streams.

    Accepted output returns once the consumer keeps up (bounded): the runner
    holds the next chunk until then.
    """
    mux = _STREAMS_BY_CONNECTION.get(str(data.get("connection_id", "")))
    if mux is None:
        # Late output after a timeout or a close.
        log.debug(
            "stream_output_unknown_connection",
            connection_id=data.get("connection_id", ""),
        )
        return ReplyDelivery.CLOSED
    raw = str(data.get("data", ""))
    if len(raw) > _LARGE_CHUNK:
        chunk = await asyncio.to_thread(_decode, raw)
    else:
        chunk = _decode(raw)
    return await mux.deliver(mux.take_output(data, chunk))


async def route_stream_closed(data: dict[str, Any]) -> ReplyDelivery:
    """Deliver a ``workspace:stream_closed`` notice to its byte stream."""
    mux = _STREAMS_BY_CONNECTION.get(str(data.get("connection_id", "")))
    if mux is None:
        # Late notice after a timeout or a close.
        log.debug(
            "stream_closed_unknown_connection",
            connection_id=data.get("connection_id", ""),
        )
        return ReplyDelivery.CLOSED
    return await mux.deliver(mux.take_closed(data))


def fail_streams(matches_workspace: Callable[[str], bool], error: str) -> None:
    """Fail every open byte stream whose workspace id matches the predicate."""
    for mux in list(_STREAMS_BY_CONNECTION.values()):
        if matches_workspace(str(mux.workspace_id)):
            mux.fail_all(error)


class RunnerStreamMux:
    """Byte streams (process stdio, workspace TCP) of one workspace accessor.

    Stream control events need runner ACKs (``calls``); output and close
    notices arrive through the module-level ``route_stream_*`` functions.
    """

    def __init__(
        self,
        workspace_id: str,
        *,
        guest: GuestPlatform,
        calls: StreamCalls,
        loop: asyncio.AbstractEventLoop | None,
        on_stderr: Callable[[str, bytes], None] | None = None,
    ) -> None:
        """Open streams through *calls*; *on_stderr* gets stderr (logging only)."""
        self.workspace_id = workspace_id
        self.guest = guest
        self._calls = calls
        self._loop = loop
        self._on_stderr = on_stderr
        self._byte_streams: dict[str, StreamState] = {}
        self._guard = StreamGuard(
            calls, workspace_id, self._byte_streams, fail=self._fail
        )
        self._closes: set[asyncio.Task[None]] = set()

    def _identity(self, connection_id: str) -> runner_events.StreamClose:
        return {"connection_id": connection_id, "workspace_id": self.workspace_id}

    def _register(self, state: StreamState) -> None:
        """Route the runner's events of one stream from now on."""
        connection_id = state.connection_id
        state.opened_at = asyncio.get_running_loop().time()
        state.writer = StreamWriter(
            self._calls,
            self._identity(connection_id),
            fail=functools.partial(self._fail, state),
        )
        self._byte_streams[connection_id] = state
        _STREAMS_BY_CONNECTION[connection_id] = self

    def _unregister(self, connection_id: str) -> None:
        """Drop all routing state for one byte stream."""
        state = self._byte_streams.pop(connection_id, None)
        if _STREAMS_BY_CONNECTION.get(connection_id) is self:
            _STREAMS_BY_CONNECTION.pop(connection_id, None)
        if state is not None:
            state.finish()
        self._guard.update()

    def _state_for(self, connection_id: str) -> StreamState | None:
        """Return the stream *connection_id*, or the newest one when empty."""
        if connection_id:
            return self._byte_streams.get(str(connection_id))
        if self._byte_streams:
            return next(reversed(list(self._byte_streams.values())))
        return None

    def stderr_excerpt(self, connection_id: str = "") -> str:
        """Return the sanitized stderr excerpt for *connection_id* (or last).

        Secret-free and bounded (see
        :func:`common.stream_diagnostics.sanitize_stderr_excerpt`):
        safe to attach to logs and skip notes. With no id, the most
        recently registered stream wins; unknown ids yield ``""``.
        """
        state = self._state_for(connection_id)
        return "" if state is None else state.stderr_excerpt()

    def diagnostics(self, connection_id: str = "") -> dict[str, Any]:
        """Return secret-free lifecycle counters for one stream (or last).

        ``stderr_excerpt`` is the sanitized tail (bounded); counters
        (bytes, age, exit) tell "spawned but silent" apart from "died
        loudly" without touching payload content.
        """
        state = self._state_for(connection_id)
        return {} if state is None else state.diagnostics()

    async def deliver(self, work: Coroutine[Any, Any, ReplyDelivery]) -> ReplyDelivery:
        """Run *work* on the loop that owns the streams."""
        loop = self._loop
        if loop is None or not loop.is_running() or loop is asyncio.get_running_loop():
            return await work
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(work, loop))

    async def take_output(
        self, data: dict[str, Any], chunk: bytes | None
    ) -> ReplyDelivery:
        """Queue one output chunk (*chunk*: its bytes, ``None`` when invalid).

        Output that cannot be right ends the stream: a consumer must not go on
        with bytes missing.
        """
        connection_id = str(data.get("connection_id", ""))
        state = self._byte_streams.get(connection_id)
        if state is None or state.closed:
            return ReplyDelivery.CLOSED
        if str(data.get("workspace_id", "")) != self.workspace_id:
            log.warning("stream_output_workspace_mismatch", connection_id=connection_id)
            return ReplyDelivery.CLOSED
        stream = str(data.get("stream", "stdout"))
        position = data.get("position")
        if chunk is None or stream not in state.received or (position or 0) < 0:
            self._fail(state, "invalid output")
            return ReplyDelivery.CLOSED
        intake = state.accept(stream, chunk, position)
        if intake is Intake.FULL and position is not None:
            return ReplyDelivery.RETRY
        if intake is not Intake.TAKEN:
            # LEGACY(runner-without-capabilities): output without a position is
            # not sent again, so a full queue loses it as well.
            missing = intake is Intake.GAP
            self._fail(
                state, "output is missing" if missing else "stream queue overflow"
            )
            return ReplyDelivery.CLOSED
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(state.drained.wait(), STREAM_PACE_TIMEOUT)
        return ReplyDelivery.ACCEPTED

    async def take_closed(self, data: dict[str, Any]) -> ReplyDelivery:
        """End one byte stream with the runner's close notice."""
        connection_id = str(data.get("connection_id", ""))
        state = self._byte_streams.get(connection_id)
        if state is None:
            return ReplyDelivery.CLOSED
        if str(data.get("workspace_id", "")) != self.workspace_id:
            log.warning("stream_closed_workspace_mismatch", connection_id=connection_id)
            return ReplyDelivery.CLOSED
        if state.closed:
            return ReplyDelivery.ACCEPTED
        error = data.get("error")
        if error:
            state.finish(error=str(error))
        else:
            state.finish(exit_code=data.get("exit_code"))
        self._guard.update()
        # One structured line per stream close: exit code / close error plus
        # lifecycle counters. This is the line that answers "did the server
        # die, and when" — stderr content itself stays in the sanitized
        # excerpt only.
        diagnostics = state.diagnostics()
        del diagnostics["stderr_excerpt"]
        log.info("stream_closed", workspace_id=self.workspace_id, **diagnostics)
        return ReplyDelivery.ACCEPTED

    def _fail(self, state: StreamState, error: str) -> None:
        """End a stream here and at the runner (best effort).

        No process keeps running without a consumer, and the error stays
        visible: the consumer gets a StreamClosedError after what is queued.
        """
        if state.closed:
            return
        state.finish(error=error)
        self._guard.update()
        log.warning("stream_failed", connection_id=state.connection_id, error=error)
        self._start_close(state.connection_id)

    def fail_all(self, error: str) -> None:
        """Fail every open byte stream (its workspace stops; from any thread)."""

        def fail() -> None:
            for state in list(self._byte_streams.values()):
                state.finish(error=error)
            self._guard.update()

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if self._loop is None or running is self._loop:
            fail()
            return
        with contextlib.suppress(RuntimeError):  # The loop is closed.
            self._loop.call_soon_threadsafe(fail)

    async def receive(self, connection_id: str) -> bytes:
        """Return the next stdout chunk for *connection_id* (``b""`` = EOF).

        No idle timeout: MCP connections may stay idle for a long time.
        Startup/request timeouts are enforced by the later MCP layer, not
        here.  Cancellation still propagates (and the caller closes the
        stream remotely via :meth:`RunnerByteStream.aclose`).
        """
        state = self._byte_streams.get(connection_id)
        if state is None:
            raise StreamClosedError(f"stream {connection_id!r} is not open")
        while not (state.closed and state.queue.empty()):
            item = await state.take()
            if item.get("type") == "closed":
                break
            data = item.get("data", b"")
            if item.get("stream") != "stderr":
                return data
            self._forward_stderr(connection_id, data)
        if state.close_error:
            raise StreamClosedError(
                f"stream {connection_id!r} closed: {state.close_error}"
            )
        return b""

    def _forward_stderr(self, connection_id: str, data: bytes) -> None:
        """Hand relay stderr to the stderr callback (logging only)."""
        if self._on_stderr is None:
            log.debug("stream_stderr_dropped", connection_id=connection_id)
            return
        try:
            self._on_stderr(connection_id, data)
        except Exception:
            # Diagnostics must never break the stdout stream.
            log.warning(
                "stream_stderr_callback_failed",
                connection_id=connection_id,
                exc_info=True,
                secret_safe=True,
            )

    async def send(self, connection_id: str, data: bytes) -> None:
        """Write bounded bytes to one stream (ACK each input event)."""
        state = self._byte_streams.get(connection_id)
        if state is None or state.closed:
            raise StreamClosedError(f"stream {connection_id!r} is not open")
        if not data:
            raise ValueError("data must be non-empty bytes")
        if len(data) > WorkspaceByteStream.MAX_CHUNK_SIZE:
            raise ValueError(
                "stream write exceeds "
                f"{WorkspaceByteStream.MAX_CHUNK_SIZE} byte chunk limit"
            )
        if state.writer is not None and self._calls.resuming is not None:
            await state.writer.write(data)
            return
        # LEGACY(runner-without-capabilities): it would apply a copy again.
        payload: runner_events.StreamInput = {
            "connection_id": connection_id,
            "workspace_id": self.workspace_id,
            "data": base64.b64encode(data).decode("ascii"),
        }
        try:
            result = await self._calls.once(
                runner_events.WORKSPACE_STREAM_INPUT, payload
            )
        except (TimeoutError, RunnerAccessorError) as exc:
            raise StreamClosedError(
                f"stream {connection_id!r} send failed: {exc}"
            ) from exc
        if result.get("ok") is False:
            raise StreamClosedError(
                f"stream {connection_id!r} send rejected: "
                f"{result.get('error', 'unknown error')}"
            )

    async def send_eof(self, connection_id: str) -> None:
        """Half-close one stream stdin (graceful EOF, best effort)."""
        state = self._byte_streams.get(connection_id)
        if state is None or state.closed:
            return
        if state.writer is not None and self._calls.resuming is not None:
            await state.writer.write_eof()
            return
        try:
            await asyncio.shield(
                self._calls.once(
                    runner_events.WORKSPACE_STREAM_CLOSE,
                    {**self._identity(connection_id), "eof": True},
                )
            )
        except Exception:
            # Best effort: the close notice or the reader's EOF still ends it.
            log.info(
                "stream_eof_failed",
                connection_id=connection_id,
                exc_info=True,
                secret_safe=True,
            )

    async def close(self, connection_id: str) -> None:
        """Join remote cleanup; retain managed identity on unverified closure."""
        state = self._byte_streams.get(connection_id)
        if state is not None and state.managed:
            result = await cleanup_rpc(self._close_managed(connection_id))
            if result.get("ok") is not True or result.get("closed") is not True:
                raise StreamClosedError("Managed process closure was not confirmed")
        else:
            closing = self._start_close(connection_id)
            link = self._calls.link
            if link is None or link.connected:
                # A runner that is away closes the stream after its return.
                await cleanup_rpc(asyncio.wait({closing}, timeout=_CLOSE_SECONDS))
        self._unregister(connection_id)

    async def _close_managed(self, connection_id: str) -> Ack:
        """Close a managed process within the accessor's timeout."""
        event = runner_events.WORKSPACE_STREAM_CLOSE
        payload = self._identity(connection_id)
        if self._calls.resuming is None:
            return await self._calls.once(event, payload)
        budget = self._calls.resolve_timeout(None)
        async with asyncio.timeout(budget):
            return (await self._calls.repeated(event, payload, budget=budget)).ack

    def _start_close(self, connection_id: str) -> asyncio.Task[None]:
        """Close a stream at the runner without holding up its consumer."""
        task = asyncio.get_running_loop().create_task(self._close(connection_id))
        self._closes.add(task)
        task.add_done_callback(self._closes.discard)
        return task

    async def _close(self, connection_id: str) -> None:
        event = runner_events.WORKSPACE_STREAM_CLOSE
        payload = self._identity(connection_id)
        grace = settings.RUNNER_RECONNECT_GRACE_SECONDS
        try:
            if self._calls.resuming is None:
                await self._calls.once(event, payload)
                return
            async with asyncio.timeout(grace):
                await self._calls.repeated(
                    event, payload, budget=grace, settled=confirmed_or_closed
                )
        except Exception:
            # Task boundary: the runner learns it from its next output, or ends
            # the stream when nobody answers for it.
            log.info(
                "stream_close_failed",
                connection_id=connection_id,
                exc_info=True,
                secret_safe=True,
            )

    async def wait_closed(self, connection_id: str) -> int | None:
        """Wait for the runner close notice (exit code when known).

        No default timeout: waits until the runner closes the stream,
        the stream fails, or the waiter is cancelled (cancel still
        triggers a remote close via the stream's ``aclose``).
        """
        state = self._byte_streams.get(connection_id)
        if state is None:
            return None
        await state.close_event.wait()
        if state.close_error:
            raise StreamClosedError(
                f"stream {connection_id!r} closed: {state.close_error}"
            )
        return state.exit_code

    def idle(self, connection_id: str) -> bool:
        """Whether a stream is open with nothing left to receive."""
        state = self._byte_streams.get(connection_id)
        return state is not None and not state.closed and state.queue.empty()

    async def _open(
        self, start_payload: runner_events.StreamStart, deadline: float | None
    ) -> RunnerByteStream:
        """Register state, ACK the open, and return the byte stream.

        On any open failure (runner timeout/reject) the local state is
        rolled back *and* a best-effort remote close is sent so a slow
        runner that accepted the spawn late does not leak the process.
        """
        connection_id = start_payload["connection_id"]
        if not connection_id:
            raise ValueError("connection_id must not be empty")
        if connection_id in self._byte_streams:
            raise ValueError(f"Duplicate connection_id: {connection_id!r}")
        state = StreamState(
            connection_id,
            kind=start_payload["kind"],
            managed=start_payload.get("owner") is not None,
        )
        self._register(state)
        try:
            result = await self._start(state, start_payload, deadline)
            if result.get("ok") is False:
                error = result.get("error", "unknown error")
                raise StreamClosedError(
                    f"stream {connection_id!r} open rejected: {error}"
                )
        except BaseException:
            # Startup deadlines and user aborts cancel the open task.
            # Release routing state and close any late runner spawn just
            # as for an ordinary open failure.
            self._start_close(connection_id)
            self._unregister(connection_id)
            raise
        self._guard.update()
        return RunnerByteStream(
            self,
            self.workspace_id,
            connection_id,
            direct=result.get("direct") is True,
        )

    async def _start(
        self,
        state: StreamState,
        payload: runner_events.StreamStart,
        deadline: float | None,
    ) -> Ack:
        """Start a stream; the runner starts an id once, however often it is asked."""
        event = runner_events.WORKSPACE_STREAM_START
        link = self._calls.resuming
        if link is None:
            result = await self._calls.once(event, payload, deadline)
            if self._calls.link is not None:
                state.runner = self._calls.link.connection
            return result
        budget = self._calls.resolve_timeout(deadline)
        first_process = link.connection.process_epoch
        try:
            async with asyncio.timeout(budget):
                result, connection = await self._calls.repeated(
                    event, payload, budget=budget
                )
        except TimeoutError as exc:
            raise TimeoutError(
                f"Harness request '{event}' timed out after {budget:.1f}s"
            ) from exc
        if (
            state.kind == "tcp"
            and connection.process_epoch != first_process
            and any(state.received.values())
        ):
            # The output may be that of a connection which ended with it.
            raise StreamClosedError("the runner was restarted during the start")
        state.runner = connection
        return result

    async def open_process(self, launch: ProcessStreamLaunch) -> WorkspaceByteStream:
        """Open stdio with independent runner ownership and isolation profile.

        ``launch.timeout`` bounds the runner's start ACK (default: the
        accessor's).
        """
        owner = launch.owner
        process_profile = launch.process_profile
        _check_process_profile(process_profile, owner=owner, env=launch.env)
        safe_workdir = sanitize_exec_workdir(launch.workdir, self.guest)
        argv = [str(part) for part in launch.command]
        if not argv:
            raise ValueError("command must be a non-empty argv list")
        if any(not part or "\x00" in part for part in argv):
            raise ValueError("Invalid command argv entry")
        connection_id = new_correlation_id()
        log.info(
            "stream_open",
            connection_id=connection_id,
            workspace_id=self.workspace_id,
            kind="process",
            # argv[0] only: full args may embed flags/paths that echo
            # secrets in some setups; the runner logs nothing either.
            command=argv[0],
            workdir=safe_workdir,
        )
        start: runner_events.StreamStart = {
            "connection_id": connection_id,
            "workspace_id": self.workspace_id,
            "kind": "process",
            "command": argv,
            "workdir": safe_workdir,
            "env": dict(launch.env or {}),
        }
        if owner is not None:
            start["owner"] = dict(owner)
        if process_profile is not None:
            start["process_profile"] = process_profile
        try:
            return await self._open(start, launch.timeout)
        except Exception as exc:
            log.warning(
                "stream_open_failed",
                connection_id=connection_id,
                workspace_id=self.workspace_id,
                kind="process",
                command=argv[0],
                error_type=type(exc).__name__,
            )
            raise

    async def open_tcp(
        self,
        host: str,
        port: int,
        *,
        tls: bool = False,
        server_hostname: str | None = None,
        deadline: float | None = None,
    ) -> WorkspaceByteStream:
        """Open a workspace-local TCP stream (DNS+connect in workspace)."""
        clean_host = validate_workspace_host(host)
        clean_port = _validate_tcp_port(port)
        connection_id = new_correlation_id()
        return await self._open(
            {
                "connection_id": connection_id,
                "workspace_id": self.workspace_id,
                "kind": "tcp",
                "host": clean_host,
                "port": clean_port,
                "tls": bool(tls),
                "server_hostname": (server_hostname or "").strip() or clean_host,
            },
            deadline,
        )


def _check_process_profile(
    process_profile: ProcessProfile | None,
    *,
    owner: dict[str, str] | None,
    env: dict[str, str] | None,
) -> None:
    """Reject profiles without a managed owner and helpers with an environment."""
    if process_profile is None:
        return
    if process_profile not in ("agent", "helper"):
        raise ValueError("Invalid process profile")
    if owner is None:
        raise ValueError("Process profiles require a managed owner")
    if process_profile == "helper" and env:
        raise ValueError("Helper processes require an empty environment")
