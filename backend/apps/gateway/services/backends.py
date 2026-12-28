"""Backends in workspaces: the persistent processes the gateway forwards to.

An ingress (the mobile app gateway, web previews) authenticates a request
and hands over a :class:`BackendGrant`: who may reach which workspace. This
service checks that the grant still holds, makes sure the workspace runs
(resuming a stopped one), starts the named persistent process when it is not
running, finds the port it listens on and opens connections to it. Web
previews also reach the other app ports of the workspace: ports of processes
OpenCuria started, never its own services (``common.listening_ports``).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import time
import uuid
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass, field
from typing import NamedTuple

import structlog
from asgiref.sync import sync_to_async

from apps.gateway.addresses import ProcessAddress
from apps.gateway.http1 import KeptStream
from apps.gateway.services.connections import (
    ConnectionKey,
    NoFreeConnectionError,
    WorkspaceConnections,
)
from apps.gateway.services.lookups import Lookups
from apps.gateway.services.ports import (
    GatewayRunners,
    GatewayShellFactory,
    ProcessView,
    process_view,
)
from apps.harness.access.base import WorkspaceAccessor, WorkspaceByteStream
from apps.harness.access.runner_accessor import create_harness_accessor
from apps.runners.enums import ProcessKind, ProcessStatus
from apps.runners.services.composition import get_runner_service
from common.exceptions import ServiceError
from common.listening_ports import (
    LISTENING_COMMAND,
    PAGE_PROBE,
    PAGE_PROBE_LIMIT,
    ListeningSnapshot,
    page_port,
    page_score,
    parse_listening,
)
from common.shared_reads import SharedReads
from common.workspace_lifecycle import LaunchFacts, WorkspaceOperation
from common.workspace_lifecycle import WorkspaceStatus as Status
from common.workspace_sharing import WorkspaceAccess

log = structlog.get_logger(__name__)

#: How long one request waits for a stopped workspace to resume. Requests
#: that wait longer get 503 with Retry-After; the resume continues.
WORKSPACE_WAIT_SECONDS = 40.0
#: How long one request waits for a started process to listen.
PORT_WAIT_SECONDS = 25.0
#: How long one request waits for another start of the process to confirm.
PROCESS_START_WAIT_SECONDS = 10.0
#: Detected ports are reused this long (a failed connection forgets them).
#: Requests that come after the refresh age renew them in the background.
PORT_CACHE_SECONDS = 15.0
PORT_REFRESH_SECONDS = 10.0
#: Gateway traffic keeps the workspace from stopping for inactivity.
ACTIVITY_TOUCH_SECONDS = 60.0
#: WebSockets per workspace; HTTP connections have their own limit
#: (``apps.gateway.services.connections``).
WEBSOCKETS_PER_WORKSPACE = 4
STREAM_OPEN_TIMEOUT = 20.0
PROBE_TIMEOUT = 10.0
#: How long the page probe of one port may take, and how many ports it asks.
PAGE_PROBE_TIMEOUT = 3.0
PAGE_PROBE_PORTS = 8
#: Known app ports are reused this long; an unknown port is looked up again,
#: at most once per APP_PORTS_RECHECK_SECONDS (a page polling a closed port).
APP_PORTS_CACHE_SECONDS = 5.0
APP_PORTS_REFRESH_SECONDS = 3.0
APP_PORTS_RECHECK_SECONDS = 1.0


class BackendError(ServiceError):
    """A backend request that cannot be forwarded, with its HTTP status."""

    def __init__(
        self,
        message: str,
        *,
        status: int,
        code: str,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message=message, code=code)
        self.status = status
        self.retry_after = retry_after


def _unavailable(message: str, retry_after: int = 5) -> BackendError:
    return BackendError(
        message, status=503, code="backend_unavailable", retry_after=retry_after
    )


def _busy() -> BackendError:
    return _unavailable(
        "Too many open connections to the workspace; try again shortly.", 2
    )


def _running_pid(process: ProcessView) -> int:
    """Return the pid of the running process; 503 while it starts."""
    if process.pid is None:
        raise _unavailable(f"Process '{process.name}' is starting.", 2)
    return process.pid


class _NotListeningError(Exception):
    """The process runs, but its port is not open yet."""


class _ProcessExitedError(Exception):
    """The process ended while the gateway waited for it to listen."""

    def __init__(self, process: ProcessView) -> None:
        super().__init__(process.name)
        self.process = process


def _exited(process: ProcessView) -> BackendError:
    code = process.exit_code
    return BackendError(
        f"Process '{process.name}' exited"
        + (f" with code {code}" if code is not None else "")
        + (f". Logs: {process.log_path}" if process.log_path else ".")
        + " It restarts with the next request.",
        status=502,
        code="backend_process_exited",
    )


def _named(processes: list[ProcessView], label: str) -> ProcessView:
    """Return the process called *label* (in any case)."""
    matches = [p for p in processes if (p.name or "").lower() == label]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise BackendError(
            f"Several processes are named '{label}' (in different case); "
            "rename all but one.",
            status=409,
            code="backend_process_ambiguous",
        )
    names = sorted({p.name for p in processes if p.name})
    available = f" Available: {', '.join(names)}." if names else ""
    raise BackendError(
        f"The workspace has no process named '{label}'. Keep the server "
        f"running with process_start(name='{label}', for_user=true)."
        f"{available}",
        status=404,
        code="backend_process_not_found",
    )


@dataclass(frozen=True)
class BackendGrant:
    """What an ingress authenticated: a user who may reach a workspace.

    The grant is checked again on every request: the workspace must still
    exist, and the user, still an active member of the organization, must
    own it or have it shared with them (previews are enough).
    """

    workspace_id: uuid.UUID
    organization_id: uuid.UUID
    user_id: int


@dataclass(frozen=True)
class BackendTarget:
    """A running workspace process and the port requests go to."""

    #: Whom it was resolved for: kept connections never change hands.
    user_id: int
    workspace_id: uuid.UUID
    process_id: uuid.UUID
    process_name: str
    pid: int
    port: int
    address: ProcessAddress


class _PortKey(NamedTuple):
    """What a detected port belongs to: a process run and what it was asked for."""

    workspace_id: uuid.UUID
    pid: int
    port: int | None
    pages: bool


class _WorkspaceFacts(NamedTuple):
    """What the backend stores about a workspace, read for one request."""

    state: LaunchFacts
    #: Its persistent processes.
    processes: list[ProcessView]


async def _runner_accessor(workspace_id: str) -> WorkspaceAccessor:
    return await create_harness_accessor(get_runner_service(), workspace_id)


class WorkspaceBackendService:
    """Routes gateway requests to persistent processes of a workspace.

    One instance serves every ingress for the process lifetime: it keeps the
    per-workspace locks, connection budgets and short-lived port cache.
    """

    def __init__(
        self,
        runners: Callable[[], GatewayRunners] = get_runner_service,
        accessor_factory: GatewayShellFactory | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._runners = runners
        self._accessor_factory = accessor_factory or _runner_accessor
        self._clock = clock
        self._locks: dict[tuple[str, ...], asyncio.Lock] = {}
        self._connections: dict[uuid.UUID, WorkspaceConnections] = {}
        self._websockets: dict[uuid.UUID, asyncio.Semaphore] = {}
        self._ports: Lookups[_PortKey, int] = Lookups(
            clock, max_age=PORT_CACHE_SECONDS, refresh_age=PORT_REFRESH_SECONDS
        )
        #: App ports per workspace; None when nothing runs in it.
        self._apps: Lookups[uuid.UUID, dict[int, ProcessView] | None] = Lookups(
            clock,
            max_age=APP_PORTS_CACHE_SECONDS,
            refresh_age=APP_PORTS_REFRESH_SECONDS,
        )
        self._touched: dict[uuid.UUID, float] = {}
        # A page loads many files at once: equal checks share their reads.
        self._facts = SharedReads(self._read_facts)

    async def admits(self, grant: BackendGrant) -> bool:
        """Whether the grant still holds; for connections that stay open."""
        return await self._facts(grant) is not None

    # -- Resolving a backend ----------------------------------------------

    async def resolve(
        self, grant: BackendGrant, address: ProcessAddress
    ) -> BackendTarget:
        """Find (and if needed start) the process *address* names.

        Raises:
            BackendError: With the status the gateway answers.
        """
        workspace_id = grant.workspace_id
        processes = await self._running_workspace(grant)
        process = _named(processes, address.name.lower())
        process = await self._ensure_process_running(workspace_id, process)
        try:
            port = await self._port(workspace_id, process, address)
        except _ProcessExitedError as gone:
            # It died after the last heartbeat or while starting: once more.
            process = await self._ensure_process_running(workspace_id, gone.process)
            try:
                port = await self._port(workspace_id, process, address)
            except _ProcessExitedError as again:
                raise _exited(again.process) from None
        await self._touch(workspace_id)
        return BackendTarget(
            user_id=grant.user_id,
            workspace_id=workspace_id,
            process_id=process.id,
            process_name=process.name,
            pid=_running_pid(process),
            port=port,
            address=address,
        )

    async def resolve_port(self, grant: BackendGrant, port: int) -> BackendTarget:
        """Return the app port *port* of the workspace and the process behind it.

        Only ports of processes OpenCuria started (or their descendants) are
        app ports. Nothing is started or waited for: like a browser in the
        workspace, a request to a closed port fails at once.

        Raises:
            BackendError: 502 when no app listens on *port*.
        """
        workspace_id = grant.workspace_id
        await self._running_workspace(grant)
        owner = await self._app_port_owner(workspace_id, port)
        if owner is None:
            raise BackendError(
                f"Nothing started through OpenCuria listens on port {port} of "
                "the workspace.",
                status=502,
                code="backend_port_closed",
            )
        await self._touch(workspace_id)
        return BackendTarget(
            user_id=grant.user_id,
            workspace_id=workspace_id,
            process_id=owner.id,
            process_name=owner.name,
            pid=_running_pid(owner),
            port=port,
            address=ProcessAddress(owner.name, port),
        )

    def forget(self, target: BackendTarget) -> None:
        """Drop the cached port after a failed connection (re-detect next time)."""
        address = target.address
        self._ports.forget(
            _PortKey(target.workspace_id, target.pid, address.port, address.pages)
        )
        self._apps.forget(target.workspace_id)

    @contextlib.asynccontextmanager
    async def keep_active(self, workspace_id: uuid.UUID) -> AsyncGenerator[None]:
        """Count a long request or socket as workspace activity while it lasts."""

        async def touch() -> None:
            while True:
                await asyncio.sleep(ACTIVITY_TOUCH_SECONDS)
                await self._touch(workspace_id)

        task = asyncio.create_task(touch())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def open_stream(self, target: BackendTarget) -> WorkspaceByteStream:
        """Open a TCP connection to the target port for one HTTP request.

        Connections count against the workspace's limit until they close.

        Raises:
            BackendError: 503 when the workspace has no free connection.
        """
        return await self._http_connection(target, reuse=False)

    async def reuse_stream(self, target: BackendTarget) -> KeptStream:
        """Return a connection for a request that only reads: a kept one if any.

        It serves only requests of the target's user, process and port.

        Raises:
            BackendError: 503 when the workspace has no free connection.
        """
        return await self._http_connection(target, reuse=True)

    async def open_websocket(self, target: BackendTarget) -> WorkspaceByteStream:
        """Open a TCP connection to the target port for a WebSocket.

        Raises:
            BackendError: 503 when the workspace has too many: sockets are
                long-lived, so nobody waits for one.
        """
        limit = self._websockets.setdefault(
            target.workspace_id, asyncio.Semaphore(WEBSOCKETS_PER_WORKSPACE)
        )
        if limit.locked():
            raise _busy()
        await limit.acquire()
        try:
            stream = await self._dial(target)
        except BaseException:
            limit.release()
            raise
        return self._connections_to(target.workspace_id).watch(stream, limit.release)

    # -- Steps ------------------------------------------------------------

    async def _http_connection(
        self, target: BackendTarget, *, reuse: bool
    ) -> KeptStream:
        try:
            return await self._connections_to(target.workspace_id).connect(
                ConnectionKey(target.user_id, target.pid, target.port),
                functools.partial(self._dial, target),
                reuse=reuse,
            )
        except NoFreeConnectionError as exc:
            raise _busy() from exc

    def _connections_to(self, workspace_id: uuid.UUID) -> WorkspaceConnections:
        return self._connections.setdefault(workspace_id, WorkspaceConnections())

    async def _dial(self, target: BackendTarget) -> WorkspaceByteStream:
        accessor = await self._accessor_factory(str(target.workspace_id))
        return await accessor.open_tcp(
            "localhost", target.port, timeout=STREAM_OPEN_TIMEOUT
        )

    def _lock(self, *key: str) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    async def _read_facts(self, grant: BackendGrant) -> _WorkspaceFacts | None:
        """Read what a request needs to know; None when the grant does not hold."""
        runners = self._runners()
        workspace_id = grant.workspace_id

        def read() -> _WorkspaceFacts | None:
            if not runners.workspace_access.has_active_access(
                grant.user_id,
                workspace_id,
                organization_id=grant.organization_id,
                access=WorkspaceAccess.PREVIEWS,
            ):
                return None
            state = runners.workspace_lifecycle.get_workspace_launch_state(workspace_id)
            records = runners.process_manager.stored_processes(
                workspace_id, kinds=(ProcessKind.PERSISTENT.value,)
            )
            return _WorkspaceFacts(state, [process_view(record) for record in records])

        return await sync_to_async(read)()

    async def _authorized(self, grant: BackendGrant) -> _WorkspaceFacts:
        facts = await self._facts(grant)
        if facts is None:
            raise BackendError(
                "The workspace no longer exists or is not shared with you.",
                status=404,
                code="backend_workspace_not_found",
            )
        return facts

    async def _running_workspace(self, grant: BackendGrant) -> list[ProcessView]:
        """Return the processes of the grant's workspace once it runs."""
        facts = await self._authorized(grant)
        if await self._ensure_workspace_running(grant.workspace_id, facts.state):
            facts = await self._authorized(grant)
        return facts.processes

    async def _state(self, workspace_id: uuid.UUID) -> LaunchFacts:
        return await sync_to_async(
            self._runners().workspace_lifecycle.get_workspace_launch_state
        )(workspace_id)

    async def _ensure_workspace_running(
        self, workspace_id: uuid.UUID, state: LaunchFacts
    ) -> bool:
        """Wait for a running workspace, resuming it when it is stopped.

        Returns whether it had to wait (*state* is what the caller just read).
        """
        deadline = self._clock() + WORKSPACE_WAIT_SECONDS
        resumed = waited = False
        while True:
            if state.status in (Status.RUNNING.value, Status.STOPPED.value) and (
                not state.runner_available
            ):
                raise _unavailable("The workspace's runner is offline.", 30)
            if (
                state.status == Status.RUNNING.value
                and not state.active_operation
                and state.current_task_id is None
            ):
                return waited
            if state.status == Status.STOPPED.value and not state.active_operation:
                if not resumed:
                    resumed = True
                    await self._resume(workspace_id)
            elif state.status not in (
                Status.RUNNING.value,
                Status.STOPPED.value,
                Status.CREATING.value,
            ):
                raise BackendError(
                    f"The workspace is {state.status or 'gone'}.",
                    status=503 if state.status == Status.FAILED.value else 404,
                    code="backend_workspace_unavailable",
                )
            if self._clock() >= deadline:
                starting = resumed or (
                    state.active_operation == WorkspaceOperation.STARTING.value
                )
                raise _unavailable(
                    "The workspace is starting; try again in a few seconds."
                    if starting
                    else "The workspace is busy; try again in a few seconds."
                )
            await asyncio.sleep(1.0)
            waited = True
            state = await self._state(workspace_id)

    async def _resume(self, workspace_id: uuid.UUID) -> None:
        async with self._lock("resume", str(workspace_id)):
            state = await self._state(workspace_id)
            if state.status != Status.STOPPED.value or state.active_operation:
                return  # Another request resumed it meanwhile.
            try:
                await self._runners().workspace_lifecycle.resume_workspace(workspace_id)
            except ServiceError as exc:
                log.info(
                    "gateway_resume_refused",
                    workspace_id=str(workspace_id),
                    error=exc.message,
                )
                raise _unavailable(
                    f"The workspace cannot start: {exc.message}", 30
                ) from exc
            log.info("gateway_workspace_resumed", workspace_id=str(workspace_id))

    async def _ensure_process_running(
        self, workspace_id: uuid.UUID, process: ProcessView
    ) -> ProcessView:
        if process.status == ProcessStatus.RUNNING.value and process.pid is not None:
            return process
        async with self._lock("process", str(process.id)):
            current = await self._get_process(workspace_id, process.id)
            # RUNNING without a pid is a start in flight (e.g. an agent's
            # restart); restarting would kill that run. Only a start that
            # never confirms is restarted.
            loop = asyncio.get_running_loop()
            deadline = loop.time() + PROCESS_START_WAIT_SECONDS
            while (
                current.status == ProcessStatus.RUNNING.value
                and current.pid is None
                and loop.time() < deadline
            ):
                await asyncio.sleep(0.5)
                current = await self._get_process(workspace_id, process.id)
            if (
                current.status == ProcessStatus.RUNNING.value
                and current.pid is not None
            ):
                return current
            try:
                started = process_view(
                    await self._runners().process_manager.restart_process(
                        workspace_id, process.id
                    )
                )
            except ServiceError as exc:
                raise BackendError(
                    f"Could not start process '{process.name}': {exc.message}",
                    status=502,
                    code="backend_process_start_failed",
                ) from exc
            log.info(
                "gateway_process_started",
                workspace_id=str(workspace_id),
                process_id=str(process.id),
                pid=started.pid,
            )
            if started.pid is None:
                raise _unavailable(f"Process '{process.name}' is starting.", 2)
            return started

    async def _get_process(
        self, workspace_id: uuid.UUID, process_id: uuid.UUID
    ) -> ProcessView:
        record = await self._runners().process_manager.get_process(
            workspace_id, process_id
        )
        return process_view(record)

    async def _snapshot(
        self, workspace_id: uuid.UUID, pid: int | None, apps: tuple[int, ...] = ()
    ) -> ListeningSnapshot:
        accessor = await self._accessor_factory(str(workspace_id))
        result = await accessor.exec_wait(LISTENING_COMMAND, timeout=PROBE_TIMEOUT)
        return parse_listening(result.stdout, pid, apps)

    async def _app_port_owner(
        self, workspace_id: uuid.UUID, port: int
    ) -> ProcessView | None:
        """Return the OpenCuria process listening (itself or a child) on *port*."""
        look_up = functools.partial(self._app_ports, workspace_id)
        owners = await self._apps.get(workspace_id, look_up)
        if owners is None or port not in owners:
            # When nothing ran, whatever started since is found at once.
            max_age = 0.0 if owners is None else APP_PORTS_RECHECK_SECONDS
            owners = await self._apps.get(workspace_id, look_up, max_age=max_age)
        return None if owners is None else owners.get(port)

    async def _app_ports(
        self, workspace_id: uuid.UUID
    ) -> dict[int, ProcessView] | None:
        """Look up the app ports and the running processes behind them.

        None when nothing runs, which costs no command in the workspace.
        """
        records = await self._runners().process_manager.list_processes(
            workspace_id, live=False
        )
        running = {
            view.pid: view
            for view in map(process_view, records)
            if view.status == ProcessStatus.RUNNING.value and view.pid is not None
        }
        if not running:
            return None
        try:
            snapshot = await self._snapshot(workspace_id, None, tuple(running))
        except (ServiceError, RuntimeError, TimeoutError) as exc:
            raise _unavailable(f"The workspace did not answer: {exc}", 5) from exc
        return {
            app_port: running[pid]
            for app_port, pid in snapshot.apps.items()
            if pid in running
        }

    async def _page_score(self, workspace_id: uuid.UUID, port: int) -> int:
        """Ask *port* for its start page (see ``common.listening_ports.page_score``)."""
        stream: WorkspaceByteStream | None = None
        head = b""
        try:
            async with asyncio.timeout(PAGE_PROBE_TIMEOUT):
                accessor = await self._accessor_factory(str(workspace_id))
                stream = self._connections_to(workspace_id).watch(
                    await accessor.open_tcp(
                        "localhost", port, timeout=PAGE_PROBE_TIMEOUT
                    )
                )
                await stream.send(PAGE_PROBE % port)
                while b"\r\n\r\n" not in head and len(head) < PAGE_PROBE_LIMIT:
                    chunk = await stream.receive()
                    if not chunk:
                        break
                    head += chunk
        except (ServiceError, RuntimeError, OSError, TimeoutError):
            # Runner and stream failures: a port that fails the probe serves no
            # pages (what came before the failure still counts).
            return page_score(head)
        finally:
            if stream is not None:
                with contextlib.suppress(Exception):
                    await stream.aclose()
        return page_score(head)

    async def _pick(
        self,
        workspace_id: uuid.UUID,
        snapshot: ListeningSnapshot,
        address: ProcessAddress,
    ) -> int | None:
        """Return the port of a snapshot that *address* names."""
        if address.port is not None or not address.pages or len(snapshot.owned) < 2:
            return snapshot.port_for(address.port)
        candidates = snapshot.owned[:PAGE_PROBE_PORTS]
        scores = await asyncio.gather(
            *(self._page_score(workspace_id, port) for port in candidates)
        )
        return page_port(dict(zip(candidates, scores, strict=True)))

    async def _port(
        self, workspace_id: uuid.UUID, process: ProcessView, address: ProcessAddress
    ) -> int:
        """Return the port to forward to, waiting while the process listens."""
        key = _PortKey(workspace_id, _running_pid(process), address.port, address.pages)
        detect = functools.partial(self._detect_port, workspace_id, process, address)
        deadline = self._clock() + PORT_WAIT_SECONDS
        delay = 0.25
        while True:
            try:
                return await self._ports.get(key, detect)
            except _NotListeningError:
                if self._clock() >= deadline:
                    what = f"port {address.port}" if address.port else "any port"
                    raise _unavailable(
                        f"Process '{process.name}' is running but not listening on "
                        f"{what} yet.",
                        3,
                    ) from None
            await asyncio.sleep(delay)
            delay = min(delay * 1.5, 1.0)

    async def _detect_port(
        self, workspace_id: uuid.UUID, process: ProcessView, address: ProcessAddress
    ) -> int:
        """Find the port in the workspace.

        Raises:
            _NotListeningError: When the process does not listen on it yet.
        """
        try:
            snapshot = await self._snapshot(workspace_id, _running_pid(process))
        except (ServiceError, RuntimeError, TimeoutError) as exc:
            raise _unavailable(f"The workspace did not answer: {exc}", 5) from exc
        port = await self._pick(workspace_id, snapshot, address)
        if port is not None:
            return port
        if snapshot.alive is False:
            current = await self._get_process(workspace_id, process.id)
            if current.status != ProcessStatus.RUNNING.value:
                raise _ProcessExitedError(current)
        raise _NotListeningError

    async def _touch(self, workspace_id: uuid.UUID) -> None:
        """Count gateway traffic as activity (throttled per workspace)."""
        now = self._clock()
        if (
            now - self._touched.get(workspace_id, float("-inf"))
            < ACTIVITY_TOUCH_SECONDS
        ):
            return
        self._touched[workspace_id] = now
        try:
            await self._runners().workspace_lifecycle.touch_workspace_activity(
                workspace_id
            )
        except Exception:  # noqa: BLE001 -- activity is best effort
            log.warning("gateway_touch_failed", workspace_id=str(workspace_id))


@dataclass
class _ServiceHolder:
    """The process-wide service, created on first use."""

    service: WorkspaceBackendService | None = field(default=None)


_holder = _ServiceHolder()


def get_backend_service() -> WorkspaceBackendService:
    """Return the process-wide service (its locks and caches span requests)."""
    if _holder.service is None:
        _holder.service = WorkspaceBackendService()
    return _holder.service
