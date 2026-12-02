"""Runner-backed workspace access via Socket.IO RPC.

The harness never touches workspace files directly. Instead,
:class:`RunnerWorkspaceAccessor` forwards every operation to the runner
that owns the workspace using ``harness:*`` Socket.IO events and
correlates responses by ``request_id``.

Protocol (backend -> runner)::

    harness:exec_wait   {request_id, workspace_id, command, workdir,
                         env, timeout}
    harness:read_file   {request_id, workspace_id, path, max_size}
    harness:write_file_start  {request_id, workspace_id, path, mode,
                               total_chunks} (zero for empty files)
    harness:write_file_chunk  {request_id, workspace_id, path, index,
                               total_chunks, content}
    harness:write_file_finish {request_id, workspace_id, path}
    harness:list        {request_id, workspace_id, path}
    harness:desktop_action {request_id, workspace_id, action, args}
    harness:cancel         {request_id, workspace_id}

Protocol (runner -> backend)::

    harness:exec_wait_result {request_id, workspace_id, exit_code,
                              stdout, stderr} or {..., error}
    harness:read_file_result {request_id, workspace_id, content, size,
                              truncated, mime} or {..., error}
    harness:read_file_chunk  {request_id, workspace_id, path, index,
                              total_chunks, content} (256 KiB base64 slices,
                              followed by a metadata-only
                              harness:read_file_result with
                              ``chunked=True`` and empty content)
    harness:write_file_result {request_id, workspace_id, ok}
                              or {..., error}
    harness:list_result      {request_id, workspace_id, entries}
                             or {..., error}
    harness:desktop_action_result {request_id, workspace_id, ok?, ...}
                                  or {..., error}

Timeouts are enforced locally with ``asyncio``; on timeout or task
cancellation a best-effort ``harness:cancel`` is sent so the runner can
stop the remote operation.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import structlog

from apps.runners.services.workspace_admission import WorkspaceAdmissionService
from common.generated import realtime_runner as runner_events

from .base import (
    CallFn,
    EmitFn,
    ExecResult,
    ProcessProfile,
    RunnerAccessorError,
    WorkspaceAccessor,
    WorkspaceByteStream,
    sanitize_exec_workdir,
    sanitize_harness_path,
)
from .file_types import DirEntry
from .guest import LINUX_GUEST, GuestPlatform, guest_for_os
from .runner_files import (
    RunnerFileTransfer,
    resolve_future,
)
from .runner_processes import RunnerProcessControl
from .runner_streams import (
    STREAM_CALL_TIMEOUT,
    RunnerStreamMux,
    owns_stream,
)

log = structlog.get_logger(__name__)

P = TypeVar("P")


DEFAULT_TIMEOUT = 60.0


# Maps in-flight request_id -> owning accessor instance. Runner reply
# handlers in ``apps.runners.realtime.sio_server`` route through this registry.
_ACCESSORS_BY_REQUEST: dict[str, RunnerWorkspaceAccessor] = {}


def owns_runner_reply(event: str, data: dict[str, Any]) -> bool:
    """Return whether this execution process owns a reply's live correlation."""
    if event in {
        runner_events.WORKSPACE_STREAM_OUTPUT,
        runner_events.WORKSPACE_STREAM_CLOSED,
    }:
        return owns_stream(str(data.get("connection_id", "")))
    return str(data.get("request_id", "")) in _ACCESSORS_BY_REQUEST


def route_harness_result(data: dict[str, Any]) -> bool:
    """Deliver a ``harness:*_result`` payload to its accessor."""
    accessor = _ACCESSORS_BY_REQUEST.get(str(data.get("request_id", "")))
    if accessor is None:
        # Late replies after a timeout, or owned by another process.
        log.debug(
            "harness_result_unknown_request",
            request_id=data.get("request_id", ""),
        )
        return False
    return accessor._deliver_result(data)


def route_harness_file_chunk(data: dict[str, Any]) -> bool:
    """Deliver a ``harness:read_file_chunk`` payload to its accessor."""
    accessor = _ACCESSORS_BY_REQUEST.get(str(data.get("request_id", "")))
    if accessor is None:
        # Late replies after a timeout, or owned by another process.
        log.debug(
            "harness_file_chunk_unknown_request",
            request_id=data.get("request_id", ""),
        )
        return False
    return accessor._deliver_file_chunk(data)


def _normalize_command(command: list[str] | str) -> list[str] | str:
    """Validate and normalize an exec command payload."""
    if isinstance(command, str):
        if not command.strip():
            raise ValueError("command must not be empty")
        return command
    args = [str(arg) for arg in command]
    if not args:
        raise ValueError("command must not be empty")
    return args


class RunnerWorkspaceAccessor(
    RunnerFileTransfer, RunnerProcessControl, WorkspaceAccessor
):
    """Workspace accessor that forwards operations to a runner.

    The ``emit`` callable sends ``(event, payload)`` to the runner that
    owns the workspace. Runner replies are routed back via the module
    level ``route_harness_*`` functions called from Socket.IO handlers.
    """

    def __init__(
        self,
        workspace_id: str,
        *,
        emit: EmitFn,
        default_timeout: float = DEFAULT_TIMEOUT,
        desktop_geometry: Callable[[], Awaitable[tuple[int, int]]] | None = None,
        call: CallFn | None = None,
        on_stderr: Callable[[str, bytes], None] | None = None,
        guest: GuestPlatform = LINUX_GUEST,
    ) -> None:
        super().__init__(workspace_id)
        self.guest = guest
        self._emit = emit
        self._default_timeout = default_timeout
        self._desktop_geometry = desktop_geometry
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        # Bounded reassembly for chunked harness reads (request_id -> state).
        # Entries expire via the read timeout and are dropped on
        # timeout/error/cancel so partial transfers never linger.
        self._file_chunks: dict[str, dict[str, Any]] = {}
        try:
            self._loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        # Stream control requires Socket.IO ACKs; file/exec RPCs use emit.
        self._streams = RunnerStreamMux(
            workspace_id,
            guest=guest,
            emit=emit,
            call=call,
            schedule=self._schedule,
            resolve_timeout=self._resolve_timeout,
            loop=self._loop,
            on_stderr=on_stderr,
        )

    def _schedule(self, callback: Callable[..., None], *args: Any) -> None:
        """Run *callback* on this accessor's loop (thread-safe).

        Socket.IO replies arrive via ``sync_to_async`` worker threads.
        ``Future.set_result`` / ``Queue.put_nowait`` must run on the loop
        that owns the waiter.
        """
        loop = self._loop
        if loop is None or not loop.is_running():
            callback(*args)
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            callback(*args)
            return
        loop.call_soon_threadsafe(callback, *args)

    # -- reply routing (called from Socket.IO handlers) -------------------

    def _deliver_result(self, data: dict[str, Any]) -> bool:
        """Resolve the pending unary request future for *data*.

        Final results of chunked reads go through
        :meth:`_accept_read_final`, which holds the future back until every
        announced chunk is buffered.
        """
        request_id = str(data.get("request_id", ""))
        future = self._pending.get(request_id)
        if future is None or future.done():
            log.warning("harness_result_no_pending", request_id=request_id)
            return False
        state = self._file_chunks.get(request_id)
        if state is not None:
            self._schedule(self._accept_read_final, request_id, future, state, data)
            return True
        self._schedule(resolve_future, future, data)
        return True

    # -- internals --------------------------------------------------------

    def _register(
        self,
        request_id: str,
        *,
        future: asyncio.Future[dict[str, Any]],
    ) -> None:
        """Track an in-flight request for reply routing."""
        _ACCESSORS_BY_REQUEST[request_id] = self
        self._pending[request_id] = future

    def _unregister(self, request_id: str) -> None:
        """Drop all routing state for *request_id*."""
        _ACCESSORS_BY_REQUEST.pop(request_id, None)
        self._pending.pop(request_id, None)
        self._file_chunks.pop(request_id, None)

    def _resolve_timeout(self, timeout: float | None) -> float:
        """Return the effective timeout for a call."""
        resolved = self._default_timeout if timeout is None else timeout
        if resolved <= 0:
            raise ValueError("timeout must be a positive number of seconds")
        return resolved

    async def _emit_cancel(self, request_id: str) -> None:
        """Best-effort cancel notification for an abandoned request."""
        with contextlib.suppress(Exception):
            await asyncio.shield(
                self._send(
                    runner_events.HARNESS_CANCEL,
                    {
                        "request_id": request_id,
                        "workspace_id": self.workspace_id,
                    },
                )
            )

    async def _await_result(
        self,
        request_id: str,
        event: runner_events.BackendToRunnerEvent[P],
        payload: P,
        timeout: float | None,
    ) -> dict[str, Any]:
        """Emit a unary request and wait for its correlated result."""
        timeout_s = self._resolve_timeout(timeout)
        future: asyncio.Future[dict[str, Any]] = (
            asyncio.get_running_loop().create_future()
        )
        self._register(request_id, future=future)
        completed = False
        try:
            await self._send(event, payload)
            result = await asyncio.wait_for(future, timeout_s)
            completed = True
            return result
        except TimeoutError as exc:
            raise TimeoutError(
                f"Harness request '{event}' timed out after {timeout_s:.1f}s"
            ) from exc
        finally:
            self._unregister(request_id)
            if not completed:
                future.cancel()
                await self._emit_cancel(request_id)

    @staticmethod
    def _raise_for_error(result: dict[str, Any], operation: str) -> None:
        """Raise RunnerAccessorError when the runner reported an error."""
        error = result.get("error")
        if error:
            raise RunnerAccessorError(f"{operation} failed: {error}")

    # -- WorkspaceAccessor API --------------------------------------------

    async def exec_wait(
        self,
        command: list[str] | str,
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> ExecResult:
        """Execute a command and return the buffered result."""
        safe_workdir = sanitize_exec_workdir(workdir, self.guest)
        normalized = _normalize_command(command)
        timeout_s = self._resolve_timeout(timeout)
        request_id = uuid.uuid4().hex
        result = await self._await_result(
            request_id,
            runner_events.HARNESS_EXEC_WAIT,
            {
                "request_id": request_id,
                "workspace_id": self.workspace_id,
                "command": normalized,
                "workdir": safe_workdir,
                "env": dict(env or {}),
                "timeout": timeout_s,
            },
            timeout,
        )
        self._raise_for_error(result, runner_events.HARNESS_EXEC_WAIT)
        return ExecResult(
            exit_code=int(result.get("exit_code", 0)),
            stdout=str(result.get("stdout", "")),
            stderr=str(result.get("stderr", "")),
        )

    async def list_dir(self, path: str) -> list[DirEntry]:
        """List directory entries in the workspace VM."""
        safe_path = sanitize_harness_path(path, self.guest)
        request_id = uuid.uuid4().hex
        result = await self._await_result(
            request_id,
            runner_events.HARNESS_LIST,
            {
                "request_id": request_id,
                "workspace_id": self.workspace_id,
                "path": safe_path,
            },
            None,
        )
        self._raise_for_error(result, runner_events.HARNESS_LIST)
        entries: list[DirEntry] = []
        raw_entries = result.get("entries", [])
        if not isinstance(raw_entries, list):
            raise RunnerAccessorError("harness:list failed: invalid entries")
        for entry in raw_entries:
            if not isinstance(entry, dict):
                continue
            is_dir = entry.get("is_dir", entry.get("type") == "directory")
            entries.append(
                DirEntry(
                    name=str(entry.get("name", "")),
                    path=str(entry.get("path", "")),
                    is_dir=bool(is_dir),
                    size=int(entry.get("size", 0) or 0),
                )
            )
        return entries

    async def desktop_action(
        self,
        action: str,
        args: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Run a desktop automation action in the workspace."""
        payload_args = dict(args or {})
        if action == "hold" and self._desktop_geometry is not None:
            width, height = await self._desktop_geometry()
            payload_args.setdefault("desktop_width", width)
            payload_args.setdefault("desktop_height", height)
        request_id = uuid.uuid4().hex
        result = await self._await_result(
            request_id,
            runner_events.HARNESS_DESKTOP_ACTION,
            {
                "request_id": request_id,
                "workspace_id": self.workspace_id,
                "action": action,
                "args": payload_args,
            },
            timeout,
        )
        self._raise_for_error(result, runner_events.HARNESS_DESKTOP_ACTION)
        return result

    # -- Background processes (direct RunnerService calls) ----------------

    # -- Generic byte streams (workspace:stream_* transport) ---------------

    async def ensure_runtime_artifact(
        self, artifact_id: str, version: str
    ) -> dict[str, Any]:
        """Provision an allowlisted runner artifact, with correlated ownership."""
        if not artifact_id or not version or len(artifact_id) > 64 or len(version) > 64:
            raise ValueError("Invalid runtime artifact identity")
        request_id = uuid.uuid4().hex
        result = await self._await_result(
            request_id,
            runner_events.WORKSPACE_ARTIFACT_ENSURE,
            {
                "workspace_id": self.workspace_id,
                "request_id": request_id,
                "artifact_id": artifact_id,
                "version": version,
            },
            600.0,
        )
        self._raise_for_error(result, runner_events.WORKSPACE_ARTIFACT_ENSURE)
        if result.get("ok") is not True or result.get("version") != version:
            raise RunnerAccessorError("Runtime artifact provisioning was not confirmed")
        return result

    # -- byte streams --------------------------------------------------------

    def get_stream_stderr_excerpt(self, connection_id: str = "") -> str:
        """Return the sanitized stderr excerpt of one stream (or the last)."""
        return self._streams.stderr_excerpt(connection_id)

    def get_stream_diagnostics(self, connection_id: str = "") -> dict[str, Any]:
        """Return secret-free lifecycle counters of one stream (or the last)."""
        return self._streams.diagnostics(connection_id)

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
        return await self._streams.open_process(
            command,
            workdir,
            env,
            timeout,
            owner=owner,
            process_profile=process_profile,
        )

    async def open_tcp(
        self,
        host: str,
        port: int,
        tls: bool = False,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> WorkspaceByteStream:
        """Open a workspace-local TCP stream (DNS+connect in workspace)."""
        return await self._streams.open_tcp(host, port, tls, server_hostname, timeout)


async def create_harness_accessor(
    service: Any,
    workspace_id: str,
    *,
    default_timeout: float = DEFAULT_TIMEOUT,
    allow_lease_cleanup: bool = False,
) -> RunnerWorkspaceAccessor:
    """Build a runner-backed accessor for *workspace_id*.

    Args:
        service: The runners ``RunnerService`` used to emit events.
        workspace_id: Workspace UUID string owned by an online runner.
        allow_lease_cleanup: Let only lease release bypass interaction admission,
            so recovery can clean failed or lifecycle-fenced workspaces.

    The accessor serves the guest OS of the workspace's image.

    Raises:
        WorkspaceNotFoundError: If the workspace does not exist.
        RunnerOfflineError: If the owning runner is offline.
    """
    import uuid as _uuid

    from asgiref.sync import sync_to_async

    from apps.runners.exceptions import (
        RunnerOfflineError,
        WorkspaceNotFoundError,
    )

    workspace_uuid = _uuid.UUID(workspace_id)
    # Each call re-reads the live runner session and the interaction fence in
    # one query: SIDs rotate on reconnect and lifecycle fences start at any time.
    interaction_target = sync_to_async(WorkspaceAdmissionService().interaction_target)

    workspace = await interaction_target(workspace_uuid, fenced=not allow_lease_cleanup)
    if workspace is None:
        raise WorkspaceNotFoundError(workspace_id)
    runner = workspace.runner
    if not runner.is_online or not runner.sid:
        raise RunnerOfflineError(str(runner.id))

    async def _live_runner(event: str, *, fenced: bool = True) -> Any:
        """Return the workspace's current online runner for one call."""
        current = await interaction_target(workspace_uuid, fenced=fenced)
        if current is None:
            raise RunnerAccessorError(
                f"{event} failed: workspace {workspace_id} not found"
            )
        live_runner = current.runner
        if not live_runner.is_online or not live_runner.sid:
            raise RunnerAccessorError(
                f"{event} failed: runner {live_runner.id} is offline"
            )
        return live_runner

    async def _emit(
        event: runner_events.BackendToRunnerEvent[P]
        | runner_events.BackendToRunnerCall[P, Any],
        payload: P,
    ) -> None:
        """Emit *event* to the workspace's current runner SID."""
        cleanup_release = (
            allow_lease_cleanup
            and event == runner_events.HARNESS_DESKTOP_ACTION
            and isinstance(payload, dict)
            and payload.get("action") == "release"
        )
        live_runner = await _live_runner(event, fenced=not cleanup_release)
        try:
            await service.runner_transport.emit_harness_event(
                live_runner, event, payload
            )
        except RunnerOfflineError as exc:
            raise RunnerAccessorError(f"{event} failed: {exc}") from exc

    from apps.runners.domain.desktop import (
        DEFAULT_DESKTOP_HEIGHT,
        DEFAULT_DESKTOP_WIDTH,
    )

    async def _desktop_geometry() -> tuple[int, int]:
        """Return the workspace's configured desktop framebuffer size."""
        current = await interaction_target(workspace_uuid)
        if current is None:
            return DEFAULT_DESKTOP_WIDTH, DEFAULT_DESKTOP_HEIGHT
        return int(current.desktop_width), int(current.desktop_height)

    async def _call(
        event: runner_events.BackendToRunnerCall[P, Any],
        payload: P,
        ack_timeout: float | None = None,
    ) -> dict[str, Any]:
        """ACKed call to the workspace's current runner (stream control)."""
        live_runner = await _live_runner(event)
        try:
            return await service.stream_transport.call_stream_event(
                live_runner,
                event,
                payload,
                ack_timeout=(
                    ack_timeout if ack_timeout is not None else STREAM_CALL_TIMEOUT
                ),
            )
        except RunnerOfflineError as exc:
            raise RunnerAccessorError(f"{event} failed: {exc}") from exc

    def _on_stderr(connection_id: str, data: bytes) -> None:
        """Record relay stderr volume (never content — may hold secrets)."""
        log.info(
            "stream_stderr",
            connection_id=connection_id,
            byte_count=len(data),
        )

    return RunnerWorkspaceAccessor(
        workspace_id,
        emit=_emit,
        default_timeout=default_timeout,
        desktop_geometry=_desktop_geometry,
        call=_call,
        on_stderr=_on_stderr,
        guest=guest_for_os(workspace.guest_os),
    )
