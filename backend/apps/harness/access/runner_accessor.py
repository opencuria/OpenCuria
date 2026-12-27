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
cancellation ``harness:cancel`` is sent until the runner confirms that it
stops the remote operation. Within its timeout a request outlives the runner's
connection: it is sent again with the same id once the runner returned.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, TypedDict, TypeVar, TypeVarTuple, Unpack

import structlog
from django.conf import settings
from django.db import InterfaceError, OperationalError
from django.utils import timezone
from typing_extensions import override

from apps.runners.domain.desktop import DEFAULT_DESKTOP_HEIGHT, DEFAULT_DESKTOP_WIDTH
from apps.runners.domain.runner_presence import RunnerPresence
from apps.runners.exceptions import (
    RunnerCallTimeoutError,
    RunnerOfflineError,
    WorkspaceNotFoundError,
)
from apps.runners.services.composition import RunnerService
from apps.runners.services.infra.runner_links import RunnerLink
from apps.runners.services.infra.runner_requests import RunnerRequest, exchange
from apps.runners.services.workspace_admission import WorkspaceAdmissionService
from common.correlation_ids import new_correlation_id
from common.generated import realtime_runner as runner_events

from .base import (
    CallFn,
    EmitFn,
    ExecResult,
    RunnerAccessorError,
    RuntimeArtifactDamagedError,
    WorkspaceByteStream,
    sanitize_exec_workdir,
    sanitize_harness_path,
)
from .file_types import DirEntry
from .guest import LINUX_GUEST, GuestPlatform, guest_for_os
from .process_launch import ProcessStreamLaunch
from .runner_files import ReadTransfer, RunnerFileTransfer, RunnerReply, raise_for_error
from .runner_processes import RunnerProcessControl
from .runner_streams import RunnerStreamMux
from .stream_calls import StreamCalls

log = structlog.get_logger(__name__)

P = TypeVar("P")
_Ts = TypeVarTuple("_Ts")


DEFAULT_TIMEOUT = 60.0
#: Seconds a runner has to confirm that it stops an abandoned request.
_CANCEL_ACK_SECONDS = 15.0
#: Longest pause before an unconfirmed cancel is repeated.
_CANCEL_RETRY_SECONDS = 5.0
#: Seconds in which a cancel is normally on its way; its caller waits no longer.
_CANCEL_WAIT_SECONDS = 0.5

#: What delivering raises when the runner may not have the event: it is away, or
#: the database, which knows where it is.
_UNCONFIRMED = (
    RunnerCallTimeoutError,
    RunnerOfflineError,
    OperationalError,
    InterfaceError,
)

# Maps in-flight request_id -> owning accessor instance. Runner reply
# handlers in ``apps.runners.realtime.sio_server`` route through this registry.
_ACCESSORS_BY_REQUEST: dict[str, RunnerWorkspaceAccessor] = {}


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
    return accessor.deliver_result(data)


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
    return accessor.deliver_file_chunk(data)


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


class AccessorOptions(TypedDict, total=False):
    """Optional runner wiring of an accessor (tests pass only what they use)."""

    #: RPC timeout in seconds; absent: DEFAULT_TIMEOUT.
    default_timeout: float
    #: Reads the desktop size; absent: None (no desktop).
    desktop_geometry: Callable[[], Awaitable[tuple[int, int]]] | None
    #: Acknowledged Socket.IO call; absent: None (stream control fails closed).
    call: CallFn | None
    #: Sends an event until the runner has handled it; absent: ``emit``.
    deliver: EmitFn
    #: Receives a stream's stderr bytes; absent: None (dropped).
    on_stderr: Callable[[str, bytes], None] | None
    #: Guest platform of the workspace; absent: LINUX_GUEST.
    guest: GuestPlatform
    #: Connection of the workspace's runner; absent: None (every message is
    #: sent once).
    link: RunnerLink | None


class RunnerWorkspaceAccessor(RunnerFileTransfer, RunnerProcessControl):
    """Workspace accessor that forwards operations to a runner.

    The ``emit`` callable sends ``(event, payload)`` to the runner that
    owns the workspace. Runner replies are routed back via the module
    level ``route_harness_*`` functions called from Socket.IO handlers.
    """

    def __init__(
        self, workspace_id: str, *, emit: EmitFn, **options: Unpack[AccessorOptions]
    ) -> None:
        super().__init__(workspace_id)
        guest = options.get("guest", LINUX_GUEST)
        self.guest = guest
        self._emit = emit
        self._deliver = options.get("deliver", emit)
        self._default_timeout = options.get("default_timeout", DEFAULT_TIMEOUT)
        self._desktop_geometry = options.get("desktop_geometry")
        self._link = options.get("link")
        self._pending: dict[str, asyncio.Future[RunnerReply]] = {}
        # Cancel notices the runner has not confirmed yet.
        self._cancels: set[asyncio.Task[None]] = set()
        # Bounded reassembly for chunked harness reads (request_id -> state).
        # Entries expire via the read timeout and are dropped on
        # timeout/error/cancel so partial transfers never linger.
        self._file_chunks: dict[str, ReadTransfer] = {}
        try:
            self._loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        # Stream control requires Socket.IO ACKs; file/exec RPCs use emit.
        self._streams = RunnerStreamMux(
            workspace_id,
            guest=guest,
            calls=StreamCalls(
                emit=emit,
                call=options.get("call"),
                link=self._link,
                resolve_timeout=self._resolve_timeout,
            ),
            loop=self._loop,
            on_stderr=options.get("on_stderr"),
        )

    @override
    def _schedule(self, callback: Callable[[*_Ts], None], *args: *_Ts) -> None:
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

    # -- request correlation ------------------------------------------------

    def _unregister(self, request_id: str) -> None:
        """Drop all routing state for *request_id*."""
        _ACCESSORS_BY_REQUEST.pop(request_id, None)
        self._pending.pop(request_id, None)
        self._file_chunks.pop(request_id, None)

    @override
    def _resolve_timeout(self, timeout: float | None) -> float:
        """Return the effective timeout for a call."""
        resolved = self._default_timeout if timeout is None else timeout
        if resolved <= 0:
            raise ValueError("timeout must be a positive number of seconds")
        return resolved

    @override
    def _runner_process(self) -> str:
        return "" if self._link is None else self._link.connection.process_epoch

    @override
    async def _answer(
        self, event: str, request: RunnerRequest[RunnerReply], deadline: float
    ) -> RunnerReply:
        """Return the reply of *request*, which has *deadline* seconds.

        Raises:
            TimeoutError: There was none in time.
            RunnerAccessorError: The runner is gone.
        """
        request_id = request.request_id
        _ACCESSORS_BY_REQUEST[request_id] = self
        self._pending[request_id] = request.reply
        completed = False
        try:
            async with asyncio.timeout(deadline):
                if self._link is None:
                    await request.send()
                    result = await request.reply
                else:
                    result = await exchange(self._link, request)
            completed = True
        except RunnerOfflineError as exc:
            raise RunnerAccessorError(f"{event} failed: {exc}") from exc
        finally:
            self._unregister(request_id)
            if not completed:
                request.reply.cancel()
                await self._cancel(request_id)
        return result

    async def _cancel(self, request_id: str) -> None:
        """Tell the runner to stop an abandoned request.

        A runner that is away or does not answer is told as soon as it can be.
        """
        task = asyncio.get_running_loop().create_task(self._emit_cancel(request_id))
        self._cancels.add(task)
        task.add_done_callback(self._cancels.discard)
        if self._link is None or self._link.connected:
            await asyncio.wait({task}, timeout=_CANCEL_WAIT_SECONDS)

    async def _emit_cancel(self, request_id: str) -> None:
        """Send the cancel of an abandoned request until the runner has it."""
        notice: runner_events.HarnessCancel = {
            "request_id": request_id,
            "workspace_id": self.workspace_id,
        }
        try:
            async with asyncio.timeout(settings.RUNNER_RECONNECT_GRACE_SECONDS):
                if self._link is None:
                    await self._deliver(runner_events.HARNESS_CANCEL, notice)
                else:
                    await self._repeat_cancel(self._link, notice)
        except Exception:
            # Cleanup boundary (runs in ``finally``): the runner times out
            # abandoned requests on its own.
            log.info(
                "harness_cancel_failed",
                request_id=request_id,
                exc_info=True,
                secret_safe=True,
            )

    async def _repeat_cancel(
        self, link: RunnerLink, notice: runner_events.HarnessCancel
    ) -> None:
        """Send a cancel, which may arrive twice, until the runner confirms it."""
        with link.watched():
            while True:
                revision = await link.ready()
                try:
                    await self._deliver(runner_events.HARNESS_CANCEL, notice)
                except _UNCONFIRMED:
                    await link.changed(revision, within=_CANCEL_RETRY_SECONDS)
                else:
                    return

    async def _await_result(
        self,
        request_id: str,
        event: runner_events.BackendToRunnerEvent[P],
        payload: P,
        deadline: float,
    ) -> RunnerReply:
        """Send a unary request and wait up to *deadline* seconds for its result."""

        async def send() -> None:
            await self._send(event, payload)

        request = RunnerRequest[RunnerReply](
            request_id, send, asyncio.get_running_loop().create_future()
        )
        try:
            result = await self._answer(event, request, deadline)
        except TimeoutError as exc:
            raise TimeoutError(
                f"Harness request '{event}' timed out after {deadline:.1f}s"
            ) from exc
        return result

    # -- WorkspaceAccessor API --------------------------------------------

    @override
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
        request_id = new_correlation_id()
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
            timeout_s,
        )
        raise_for_error(result, runner_events.HARNESS_EXEC_WAIT)
        return ExecResult(
            exit_code=int(result.get("exit_code", 0)),
            stdout=str(result.get("stdout", "")),
            stderr=str(result.get("stderr", "")),
        )

    @override
    async def list_dir(self, path: str) -> list[DirEntry]:
        """List directory entries in the workspace VM."""
        safe_path = sanitize_harness_path(path, self.guest)
        request_id = new_correlation_id()
        result = await self._await_result(
            request_id,
            runner_events.HARNESS_LIST,
            {
                "request_id": request_id,
                "workspace_id": self.workspace_id,
                "path": safe_path,
            },
            self._resolve_timeout(None),
        )
        raise_for_error(result, runner_events.HARNESS_LIST)
        entries: list[DirEntry] = []
        raw_entries: object = result.get("entries", [])
        if not isinstance(raw_entries, list):
            raise RunnerAccessorError("harness:list failed: invalid entries")
        listed: list[object] = raw_entries
        for item in listed:
            if not isinstance(item, dict):
                continue
            entry: dict[str, Any] = item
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

    @override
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
        request_id = new_correlation_id()
        result = await self._await_result(
            request_id,
            runner_events.HARNESS_DESKTOP_ACTION,
            {
                "request_id": request_id,
                "workspace_id": self.workspace_id,
                "action": action,
                "args": payload_args,
            },
            self._resolve_timeout(timeout),
        )
        raise_for_error(result, runner_events.HARNESS_DESKTOP_ACTION)
        return result

    @override
    async def ensure_runtime_artifact(
        self, artifact_id: str, version: str
    ) -> dict[str, Any]:
        """Provision an allowlisted runner artifact, with correlated ownership.

        A damaged runtime the runner could not replace raises
        :class:`RuntimeArtifactDamagedError`, whose text users may see.
        """
        if not artifact_id or not version or len(artifact_id) > 64 or len(version) > 64:
            raise ValueError("Invalid runtime artifact identity")
        request_id = new_correlation_id()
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
        if result.get("code") == "runtime_damaged":
            raise RuntimeArtifactDamagedError(artifact_id)
        raise_for_error(result, runner_events.WORKSPACE_ARTIFACT_ENSURE)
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

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> WorkspaceByteStream:
        """Open stdio with independent runner ownership and isolation profile."""
        return await self._streams.open_process(launch)

    @override
    async def open_tcp(
        self,
        host: str,
        port: int,
        *,
        tls: bool = False,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> WorkspaceByteStream:
        """Open a workspace-local TCP stream (DNS+connect in workspace)."""
        return await self._streams.open_tcp(
            host, port, tls=tls, server_hostname=server_hostname, deadline=timeout
        )


_T = TypeVar("_T")


def _requests_release(payload: object) -> bool:
    """Whether a desktop action payload releases the desktop lease."""
    if not isinstance(payload, dict):
        return False
    fields: dict[str, Any] = payload
    return fields.get("action") == "release"


def _require_found(event: str, workspace_id: str, current: _T | None) -> _T:
    if current is None:
        raise RunnerAccessorError(f"{event} failed: workspace {workspace_id} not found")
    return current


def _on_stderr(connection_id: str, data: bytes) -> None:
    """Record relay stderr volume (never content — may hold secrets)."""
    log.info("stream_stderr", connection_id=connection_id, byte_count=len(data))


class _WorkspaceRunner:
    """Reaches the runner of one workspace at its current session.

    Each call re-reads the live runner session and the interaction fence in
    one query: SIDs rotate on reconnect and lifecycle fences start at any time.
    """

    def __init__(
        self,
        service: RunnerService,
        workspace_id: str,
        link: RunnerLink,
        *,
        allow_lease_cleanup: bool,
    ) -> None:
        self.service = service
        self.workspace_id = workspace_id
        self.workspace_uuid = uuid.UUID(workspace_id)
        self.allow_lease_cleanup = allow_lease_cleanup
        self.target = WorkspaceAdmissionService.live_target
        self.link = link

    async def emit(
        self,
        event: runner_events.BackendToRunnerEvent[P]
        | runner_events.BackendToRunnerCall[P, Any],
        payload: P,
    ) -> None:
        """Emit *event* to the workspace's current runner SID.

        Raises:
            RunnerOfflineError: It is not connected at the moment.
        """
        cleanup_release = (
            self.allow_lease_cleanup
            and event == runner_events.HARNESS_DESKTOP_ACTION
            and _requests_release(payload)
        )
        current = _require_found(
            event,
            self.workspace_id,
            await self.target(self.workspace_uuid, fenced=not cleanup_release),
        )
        await self.service.runner_transport.emit_harness_event(
            self.link.reach(current.runner), event, payload
        )

    async def deliver(
        self, event: runner_events.BackendToRunnerEvent[P], payload: P
    ) -> None:
        """Send *event* and wait until the workspace's current runner handled it.

        Raises:
            RunnerOfflineError: It is not connected at the moment.
            RunnerCallTimeoutError: Nobody knows whether it arrived.
        """
        current = _require_found(
            event, self.workspace_id, await self.target(self.workspace_uuid)
        )
        await self.service.runner_transport.deliver(
            self.link.reach(current.runner),
            event,
            payload,
            ack_timeout=_CANCEL_ACK_SECONDS,
        )

    async def call(
        self,
        event: runner_events.BackendToRunnerCall[P, Any],
        payload: P,
        ack_timeout: float | None = None,
    ) -> dict[str, Any]:
        """ACKed call to the workspace's current runner (stream control).

        Raises:
            RunnerOfflineError: It is not connected at the moment.
            TimeoutError: There was no acknowledgement in time.
        """
        current = _require_found(
            event, self.workspace_id, await self.target(self.workspace_uuid)
        )
        try:
            return await self.service.stream_transport.call_stream_event(
                self.link.reach(current.runner),
                event,
                payload,
                ack_timeout=ack_timeout,
            )
        except RunnerCallTimeoutError as exc:
            raise TimeoutError(str(exc)) from exc

    async def desktop_geometry(self) -> tuple[int, int]:
        """Return the workspace's configured desktop framebuffer size."""
        current = await self.target(self.workspace_uuid)
        if current is None:
            return DEFAULT_DESKTOP_WIDTH, DEFAULT_DESKTOP_HEIGHT
        return int(current.desktop_width), int(current.desktop_height)


async def create_harness_accessor(
    service: RunnerService,
    workspace_id: str,
    *,
    default_timeout: float = DEFAULT_TIMEOUT,
    allow_lease_cleanup: bool = False,
) -> RunnerWorkspaceAccessor:
    """Build a runner-backed accessor for *workspace_id*.

    Args:
        service: The runners ``RunnerService`` used to emit events.
        workspace_id: Workspace UUID string owned by a runner that is connected
            or only away for a moment.
        default_timeout: Deadline of calls that do not pass their own.
        allow_lease_cleanup: Let only lease release bypass interaction admission,
            so recovery can clean failed or lifecycle-fenced workspaces.

    The accessor serves the guest OS of the workspace's image.

    Raises:
        WorkspaceNotFoundError: If the workspace does not exist.
        RunnerOfflineError: If the owning runner is offline.
    """
    workspace = await WorkspaceAdmissionService.live_target(
        uuid.UUID(workspace_id), fenced=not allow_lease_cleanup
    )
    if workspace is None:
        raise WorkspaceNotFoundError(workspace_id)
    if workspace.runner.presence(now=timezone.now()) is RunnerPresence.GONE:
        raise RunnerOfflineError(str(workspace.runner.id))
    link = service.runner_links.link(workspace.runner)
    runner = _WorkspaceRunner(
        service, workspace_id, link, allow_lease_cleanup=allow_lease_cleanup
    )
    return RunnerWorkspaceAccessor(
        workspace_id,
        emit=runner.emit,
        default_timeout=default_timeout,
        desktop_geometry=runner.desktop_geometry,
        call=runner.call,
        deliver=runner.deliver,
        on_stderr=_on_stderr,
        guest=guest_for_os(workspace.guest_os),
        link=link,
    )
