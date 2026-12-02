"""Runner byte streams: workspace process stdio and TCP over Socket.IO."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import uuid
from collections.abc import Callable
from typing import Any, TypeVar

import structlog

from common.generated import realtime_runner as runner_events

from .base import (
    CallFn,
    EmitFn,
    ProcessProfile,
    RunnerAccessorError,
    StreamClosedError,
    WorkspaceByteStream,
    sanitize_exec_workdir,
)
from .guest import GuestPlatform
from .shielding import cleanup_rpc
from .stream_state import (
    STREAM_PACE_TIMEOUT,
    STREAM_QUEUE_BYTES,
    STREAM_QUEUE_DEPTH,
    RunnerByteStream,
    StreamState,
)

log = structlog.get_logger(__name__)

P = TypeVar("P")


#: ACK timeout for stream control events (start/input/close).
STREAM_CALL_TIMEOUT = 15.0


def validate_workspace_host(host: str) -> str:
    """Validate a workspace-local DNS host, IP literal or localhost (fail-closed)."""
    import ipaddress as _ip
    import re as _re

    cleaned = (host or "").strip()
    if not cleaned or len(cleaned) > 255 or "\x00" in cleaned or "\n" in cleaned:
        raise ValueError(f"Invalid host: {host!r}")
    if cleaned in ("localhost", "127.0.0.1", "::1"):
        return cleaned
    try:
        _ip.ip_address(cleaned)
        return cleaned
    except ValueError:
        pass
    if not _re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,253}[A-Za-z0-9])?", cleaned):
        raise ValueError(f"Invalid host: {host!r}")
    return cleaned


def _validate_tcp_port(port: object) -> int:
    """Validate a workspace-local TCP port (1..65535)."""
    try:
        number = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid port: {port!r}") from exc
    if isinstance(port, bool) or not 1 <= number <= 65535:
        raise ValueError(f"Invalid port: {port!r}")
    return number


#: Runner -> backend stream events route by connection_id instead of
#: request_id (connection ids are globally unique per backend process).
_STREAMS_BY_CONNECTION: dict[str, RunnerStreamMux] = {}


def owns_stream(connection_id: str) -> bool:
    """Return whether this process holds the live stream *connection_id*."""
    return connection_id in _STREAMS_BY_CONNECTION


def route_stream_output(data: dict[str, Any]) -> bool:
    """Deliver a ``workspace:stream_output`` chunk to its byte stream."""
    mux = _STREAMS_BY_CONNECTION.get(str(data.get("connection_id", "")))
    if mux is None:
        # Late replies after a timeout, or owned by another process.
        log.debug(
            "stream_output_unknown_connection",
            connection_id=data.get("connection_id", ""),
        )
        return False
    return mux.deliver_output(data)


async def wait_stream_capacity(data: dict[str, Any]) -> None:
    """Hold an accepted ``workspace:stream_output`` ACK while its consumer lags.

    Streams owned by another process, or already closed, return at once.
    """
    mux = _STREAMS_BY_CONNECTION.get(str(data.get("connection_id", "")))
    if mux is not None:
        await mux.wait_capacity(str(data.get("connection_id", "")))


def route_stream_closed(data: dict[str, Any]) -> bool:
    """Deliver a ``workspace:stream_closed`` notice to its byte stream."""
    mux = _STREAMS_BY_CONNECTION.get(str(data.get("connection_id", "")))
    if mux is None:
        # Late replies after a timeout, or owned by another process.
        log.debug(
            "stream_closed_unknown_connection",
            connection_id=data.get("connection_id", ""),
        )
        return False
    return mux.deliver_closed(data)


def fail_streams(matches_workspace: Callable[[str], bool], error: str) -> None:
    """Fail every open byte stream whose workspace id matches the predicate."""
    for mux in list(_STREAMS_BY_CONNECTION.values()):
        if matches_workspace(str(mux.workspace_id)):
            mux.fail_all(error)


class RunnerStreamMux:
    """Byte streams (process stdio, workspace TCP) of one workspace accessor.

    Stream control events need runner ACKs (``call``); output and close
    notices arrive through the module-level ``route_stream_*`` functions.
    """

    def __init__(
        self,
        workspace_id: str,
        *,
        guest: GuestPlatform,
        emit: EmitFn,
        call: CallFn | None,
        schedule: Callable[..., None],
        resolve_timeout: Callable[[float | None], float],
        loop: asyncio.AbstractEventLoop | None,
        on_stderr: Callable[[str, bytes], None] | None = None,
    ) -> None:
        self.workspace_id = workspace_id
        self.guest = guest
        self._emit = emit
        self._call = call
        self._schedule = schedule
        self._resolve_timeout = resolve_timeout
        self._loop = loop
        self._on_stderr = on_stderr
        # connection_id -> StreamState (bounded queues).
        self._byte_streams: dict[str, StreamState] = {}

    async def _send(
        self,
        event: runner_events.BackendToRunnerEvent[P]
        | runner_events.BackendToRunnerCall[P, Any],
        payload: P,
    ) -> None:
        """Send a catalogue event to the runner without waiting for an ack."""
        await self._emit(event, payload)

    async def _call_ack(
        self,
        event: runner_events.BackendToRunnerCall[P, Any],
        payload: P,
        timeout: float | None,
    ) -> dict[str, Any]:
        """Send a stream control event and wait for the runner ACK."""
        if self._call is None:
            raise RunnerAccessorError(
                f"{event} failed: no acknowledgement transport configured"
            )
        timeout_s = self._resolve_timeout(timeout)
        try:
            result = await asyncio.wait_for(
                self._call(event, payload, timeout_s), timeout_s
            )
        except TimeoutError as exc:
            raise TimeoutError(
                f"Harness request '{event}' timed out after {timeout_s:.1f}s"
            ) from exc
        if not isinstance(result, dict):
            raise RunnerAccessorError(f"{event} failed: invalid acknowledgement")
        return result

    def _register(self, connection_id: str) -> StreamState:
        """Register bounded queue state for one open byte stream."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=STREAM_QUEUE_DEPTH)
        state = StreamState(connection_id, queue)
        state.opened_at = asyncio.get_running_loop().time()
        self._byte_streams[connection_id] = state
        _STREAMS_BY_CONNECTION[connection_id] = self
        return state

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
        if state is None:
            return ""
        try:
            return state.stderr_excerpt()
        except Exception:  # pragma: no cover -- logs must never break
            return ""

    def diagnostics(self, connection_id: str = "") -> dict[str, Any]:
        """Return secret-free lifecycle counters for one stream (or last).

        ``stderr_excerpt`` is the sanitized tail (bounded); counters
        (bytes, age, exit) tell "spawned but silent" apart from "died
        loudly" without touching payload content.
        """
        state = self._state_for(connection_id)
        if state is None:
            return {}
        try:
            now = asyncio.get_running_loop().time()
        except RuntimeError:  # pragma: no cover -- no running loop
            now = state.opened_at
        return {
            "connection_id": state.connection_id,
            "closed": state.closed,
            "close_error": state.close_error,
            "exit_code": state.exit_code,
            "stdout_bytes": state.stdout_bytes,
            "stderr_bytes": state.stderr_total,
            "stderr_buffered": len(state.stderr_buf),
            "age_s": round(max(0.0, now - (state.opened_at or now)), 2),
            "stderr_excerpt": self.stderr_excerpt(state.connection_id),
        }

    def _unregister(self, connection_id: str) -> None:
        """Drop all routing state for one byte stream."""
        self._byte_streams.pop(connection_id, None)
        if _STREAMS_BY_CONNECTION.get(connection_id) is self:
            _STREAMS_BY_CONNECTION.pop(connection_id, None)

    def deliver_output(self, data: dict[str, Any]) -> bool:
        """Enqueue one ``workspace:stream_output`` chunk (bounded).

        Returns ``True`` (accepted) when the chunk was validated and
        queued; ``False`` for unknown/closed/mismatched/invalid streams —
        the runner treats a negative ACK as a signal to close its side.
        """
        connection_id = str(data.get("connection_id", ""))
        state = self._byte_streams.get(connection_id)
        if state is None or state.closed:
            log.warning("stream_output_no_stream", connection_id=connection_id)
            return False
        if str(data.get("workspace_id", "")) != self.workspace_id:
            log.warning(
                "stream_output_workspace_mismatch",
                connection_id=connection_id,
            )
            return False
        stream = str(data.get("stream", "stdout"))
        if stream not in ("stdout", "stderr"):
            log.warning("stream_output_bad_stream", connection_id=connection_id)
            return False
        raw = "".join(str(data.get("data", "")).split())
        if not raw:
            log.warning("stream_output_empty", connection_id=connection_id)
            return False
        try:
            decoded = base64.b64decode(raw, validate=True)
        except Exception:
            log.warning("stream_output_bad_base64", connection_id=connection_id)
            return False
        decoded_len = len(decoded)
        if decoded_len > WorkspaceByteStream.MAX_CHUNK_SIZE:
            log.warning("stream_output_oversize", connection_id=connection_id)
            return False

        def _put() -> None:
            if state.closed:
                return
            try:
                if state.queued_bytes + decoded_len > STREAM_QUEUE_BYTES:
                    raise asyncio.QueueFull
                # Count stdout bytes at enqueue time (secret-free size
                # only; content never leaves the queue into logs).
                if stream == "stdout":
                    state.stdout_bytes += decoded_len
                else:
                    # Stderr is captured per stream (bounded, newest
                    # win): it stays out of the MCP stdout framing and
                    # is only ever surfaced as a sanitized excerpt.
                    state.append_stderr(decoded)
                state.queue.put_nowait(
                    {
                        "type": "chunk",
                        "stream": stream,
                        "data": decoded,
                        "size": decoded_len,
                    }
                )
                state.queued_bytes += decoded_len
                state.update_drained()
            except asyncio.QueueFull:
                # Overflow: mark the failure AND best-effort remote close
                # so no process keeps running without a consumer — but
                # keep the error visible: the waiting consumer still gets
                # StreamClosedError (close_error is never cleared).
                state.closed = True
                state.close_error = "stream queue overflow"
                state.close_event.set()
                state.drained.set()
                # Drain one slot for the terminal marker so a
                # blocked receiver wakes up instead of hanging.
                with contextlib.suppress(Exception):
                    with contextlib.suppress(asyncio.QueueEmpty):
                        state.queue.get_nowait()
                    state.queue.put_nowait({"type": "closed"})
                log.warning(
                    "stream_output_queue_full",
                    connection_id=connection_id,
                )
                self._request_remote_close(connection_id)

        self._schedule(_put)
        return True

    async def wait_capacity(self, connection_id: str) -> None:
        """Wait (bounded) until the stream's consumer has drained its queue.

        Called before an output chunk is ACKed: the runner holds the next
        chunk until then, so backpressure reaches the workspace process.
        """
        state = self._byte_streams.get(connection_id)
        if state is None:
            return

        async def wait() -> None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(state.drained.wait(), STREAM_PACE_TIMEOUT)

        loop = self._loop
        if loop is None or not loop.is_running() or loop is asyncio.get_running_loop():
            await wait()
            return
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(wait(), loop))

    def _request_remote_close(self, connection_id: str) -> None:
        """Best-effort remote close without touching consumer state.

        Fire-and-forget ``workspace:stream_close`` (shielded, no ACK
        wait): the local ``close_error`` is preserved so the waiting
        consumer still observes the original failure instead of a
        silent EOF.
        """

        async def _close() -> None:
            with contextlib.suppress(Exception):
                await asyncio.shield(
                    self._send(
                        runner_events.WORKSPACE_STREAM_CLOSE,
                        {
                            "connection_id": connection_id,
                            "workspace_id": self.workspace_id,
                        },
                    )
                )

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            loop.create_task(_close())
        elif self._loop is not None and self._loop.is_running():
            with contextlib.suppress(RuntimeError):
                asyncio.run_coroutine_threadsafe(_close(), self._loop)

    def deliver_closed(self, data: dict[str, Any]) -> bool:
        """Resolve one byte stream with the runner close notice."""
        connection_id = str(data.get("connection_id", ""))
        state = self._byte_streams.get(connection_id)
        if state is None:
            log.warning("stream_closed_no_stream", connection_id=connection_id)
            return False
        if str(data.get("workspace_id", "")) != self.workspace_id:
            log.warning(
                "stream_closed_workspace_mismatch",
                connection_id=connection_id,
            )
            return False

        def _close() -> None:
            state.closed = True
            error = data.get("error")
            if error:
                state.close_error = str(error)
            else:
                try:
                    code = data.get("exit_code")
                    state.exit_code = int(code) if code is not None else None
                except (TypeError, ValueError):
                    state.exit_code = None
            state.close_event.set()
            state.drained.set()
            with contextlib.suppress(asyncio.QueueFull):
                state.queue.put_nowait({"type": "closed"})
            # One structured line per stream close: exit code /
            # close error plus lifecycle counters. This is the line
            # that answers "did the server die, and when" — stderr
            # content itself stays in the sanitized excerpt only.
            log.info(
                "stream_closed",
                connection_id=connection_id,
                workspace_id=self.workspace_id,
                exit_code=state.exit_code,
                close_error=state.close_error,
                stdout_bytes=state.stdout_bytes,
                stderr_bytes=state.stderr_total,
                age_s=round(
                    max(
                        0.0,
                        asyncio.get_running_loop().time() - (state.opened_at or 0.0),
                    ),
                    2,
                )
                if state.opened_at
                else 0.0,
            )

        self._schedule(_close)
        return True

    def fail_all(self, error: str) -> None:
        """Fail every open byte stream (runner disconnect path)."""

        def _fail() -> None:
            for state in list(self._byte_streams.values()):
                state.closed = True
                state.close_error = error
                state.close_event.set()
                state.drained.set()
                with contextlib.suppress(asyncio.QueueFull):
                    state.queue.put_nowait({"type": "closed"})

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if self._loop is not None and running is not self._loop:
            with contextlib.suppress(RuntimeError):
                self._loop.call_soon_threadsafe(_fail)
                return
        _fail()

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
        while True:
            item = await state.queue.get()
            state.queued_bytes = max(0, state.queued_bytes - int(item.get("size", 0)))
            state.update_drained()
            kind = item.get("type")
            if kind == "closed":
                if state.close_error:
                    raise StreamClosedError(
                        f"stream {connection_id!r} closed: {state.close_error}"
                    )
                return b""
            if item.get("stream") == "stderr":
                if self._on_stderr is not None:
                    try:
                        self._on_stderr(connection_id, bytes(item.get("data", b"")))
                    except Exception:
                        log.warning(
                            "stream_stderr_callback_failed",
                            connection_id=connection_id,
                        )
                else:
                    log.debug(
                        "stream_stderr_dropped",
                        connection_id=connection_id,
                    )
                continue
            data = item.get("data")
            if not isinstance(data, bytes):
                raise StreamClosedError(f"stream {connection_id!r}: invalid chunk")
            return data

    async def send(self, connection_id: str, data: bytes) -> None:
        """Write bounded bytes to one stream (ACK each input event)."""
        state = self._byte_streams.get(connection_id)
        if state is None or state.closed:
            raise StreamClosedError(f"stream {connection_id!r} is not open")
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise ValueError("data must be non-empty bytes")
        if len(data) > WorkspaceByteStream.MAX_CHUNK_SIZE:
            raise ValueError(
                "stream write exceeds "
                f"{WorkspaceByteStream.MAX_CHUNK_SIZE} byte chunk limit"
            )
        payload: runner_events.StreamInput = {
            "connection_id": connection_id,
            "workspace_id": self.workspace_id,
            "data": base64.b64encode(bytes(data)).decode("ascii"),
        }
        try:
            result = await self._call_ack(
                runner_events.WORKSPACE_STREAM_INPUT, payload, None
            )
        except StreamClosedError:
            raise
        except (TimeoutError, RunnerAccessorError) as exc:
            raise StreamClosedError(
                f"stream {connection_id!r} send failed: {exc}"
            ) from exc
        if isinstance(result, dict) and result.get("ok") is False:
            raise StreamClosedError(
                f"stream {connection_id!r} send rejected: "
                f"{result.get('error', 'unknown error')}"
            )

    async def send_eof(self, connection_id: str) -> None:
        """Half-close one stream stdin (graceful EOF, best effort)."""
        state = self._byte_streams.get(connection_id)
        if state is None or state.closed:
            return
        with contextlib.suppress(Exception):
            await asyncio.shield(
                self._call_ack(
                    runner_events.WORKSPACE_STREAM_CLOSE,
                    {
                        "connection_id": connection_id,
                        "workspace_id": self.workspace_id,
                        "eof": True,
                    },
                    None,
                )
            )

    async def close(self, connection_id: str) -> None:
        """Join remote cleanup; retain managed identity on unverified closure."""
        state = self._byte_streams.get(connection_id)
        managed = bool(state is not None and state.managed)
        try:
            result = await cleanup_rpc(
                self._call_ack(
                    runner_events.WORKSPACE_STREAM_CLOSE,
                    {
                        "connection_id": connection_id,
                        "workspace_id": self.workspace_id,
                    },
                    None,
                )
            )
            if managed and (
                not isinstance(result, dict)
                or result.get("ok") is not True
                or result.get("closed") is not True
            ):
                raise StreamClosedError("Managed process closure was not confirmed")
        except Exception:
            if managed:
                raise
        else:
            self._unregister(connection_id)
            return
        self._unregister(connection_id)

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

    async def _open(
        self,
        start_payload: runner_events.StreamStart,
        timeout: float | None,
    ) -> RunnerByteStream:
        """Register state, ACK the open, and return the byte stream.

        On any open failure (runner timeout/reject) the local state is
        rolled back *and* a best-effort remote close is sent so a slow
        runner that accepted the spawn late does not leak the process.
        """
        connection_id = str(start_payload.get("connection_id", ""))
        if not connection_id:
            raise ValueError("connection_id must not be empty")
        if connection_id in self._byte_streams:
            raise ValueError(f"Duplicate connection_id: {connection_id!r}")
        state = self._register(connection_id)
        state.managed = start_payload.get("owner") is not None
        try:
            result = await self._call_ack(
                runner_events.WORKSPACE_STREAM_START, start_payload, timeout
            )
        except BaseException:
            # Startup deadlines and user aborts cancel the open task.
            # Release routing state and close any late runner spawn just
            # as for an ordinary open failure.
            self._request_remote_close(connection_id)
            self._unregister(connection_id)
            raise
        if not isinstance(result, dict) or result.get("ok") is False:
            self._request_remote_close(connection_id)
            self._unregister(connection_id)
            error = (
                result.get("error", "unknown error")
                if isinstance(result, dict)
                else "unknown error"
            )
            raise StreamClosedError(f"stream {connection_id!r} open rejected: {error}")
        _ = state
        return RunnerByteStream(self, self.workspace_id, connection_id)

    async def open_process(
        self,
        command: list[str],
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        timeout: float | None = None,
        *,
        owner: dict[str, str] | None = None,
        process_profile: ProcessProfile | None = None,
    ) -> WorkspaceByteStream:
        """Open stdio with independent runner ownership and isolation profile."""
        if process_profile is not None:
            if process_profile not in ("agent", "helper"):
                raise ValueError("Invalid process profile")
            if owner is None:
                raise ValueError("Process profiles require a managed owner")
            if process_profile == "helper" and env:
                raise ValueError("Helper processes require an empty environment")
        safe_workdir = sanitize_exec_workdir(workdir, self.guest)
        if not isinstance(command, list) or not command:
            raise ValueError("command must be a non-empty argv list")
        argv = [str(part) for part in command]
        if any(not part or "\x00" in part for part in argv):
            raise ValueError("Invalid command argv entry")
        connection_id = uuid.uuid4().hex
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
            "env": dict(env or {}),
        }
        if owner is not None:
            start["owner"] = dict(owner)
        if process_profile is not None:
            start["process_profile"] = process_profile
        try:
            return await self._open(start, timeout)
        except Exception as exc:
            log.warning(
                "stream_open_failed",
                connection_id=connection_id,
                workspace_id=self.workspace_id,
                kind="process",
                command=argv[0],
                error=f"{type(exc).__name__}: {exc}".strip()[:300],
            )
            raise

    async def open_tcp(
        self,
        host: str,
        port: int,
        tls: bool = False,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> WorkspaceByteStream:
        """Open a workspace-local TCP stream (DNS+connect in workspace)."""
        clean_host = validate_workspace_host(host)
        clean_port = _validate_tcp_port(port)
        connection_id = uuid.uuid4().hex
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
            timeout,
        )
