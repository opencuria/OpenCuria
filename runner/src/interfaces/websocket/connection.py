"""The state that the handlers of the backend connection share."""

from __future__ import annotations

import asyncio
import uuid
import weakref
from collections.abc import Awaitable, Callable
from typing import Any, NoReturn, TypeVar

import socketio
import structlog

from src.config import RunnerSettings
from src.generated import realtime_runner as protocol
from src.interfaces.base import Interface
from src.interfaces.desktop_proxy import DesktopLookups, DesktopProxy, QemuDisplays
from src.interfaces.file_transfers import UploadTransfers
from src.models import DesktopSession
from src.operations.control import Reachability
from src.operations.executor import OperationExecutor
from src.realtime import PayloadContractError, accept, conform, json_object
from src.runtime.display_stream import DisplayStream, novnc_file
from src.runtime.json_values import JsonObject
from src.service import WorkspaceService
from src.services.self_update import SelfUpdate
from src.services.system_metrics import SystemMetricsCollector
from src.versions import runner_version

from .request_ledger import RequestLedger

logger = structlog.get_logger(__name__)

P = TypeVar("P")
A = TypeVar("A")

#: Seconds the backend gets to answer one call.
_CALL_TIMEOUT = 15.0
#: Pause before a call is repeated; it doubles up to the last.
_FIRST_RETRY = 0.5
_LONGEST_RETRY = 10.0
#: Raw bytes one message carries as base64 beside its event envelope.
MAX_RAW_BYTES_PER_FRAME = (protocol.SOCKETIO_MAX_FRAME_BYTES - 64 * 1024) // 4 * 3


class Connection(Interface):
    """Backend connection state shared by the per-domain handler mixins."""

    def __init__(
        self,
        service: WorkspaceService,
        settings: RunnerSettings,
        operations: OperationExecutor,
        *,
        sio: socketio.AsyncClient,
        inventory_epoch: str,
    ) -> None:
        super().__init__(service)
        self._settings = settings
        self._sio = sio
        self._operations = operations
        self._inventory_epoch = inventory_epoch
        self._desktop_epoch = self._inventory_epoch
        self._inventory_sequence: int = 0
        self._stopping = asyncio.Event()
        #: What the backend repeats is left to the runner's next process.
        self._leaving = False
        #: Set, and replaced, whenever a connection is there again.
        self._reconnected = asyncio.Event()
        #: Whether the backend knows this process, for the installer.
        self.reachability = Reachability(connected=False)
        #: When the connection came about, by the clock of the event loop.
        self._connected_at = 0.0
        #: Calls to the backend that await its answer over this connection.
        self._calls: set[asyncio.Future[object]] = set()
        self._last_inventory_at = 0.0
        self._version = str(runner_version())
        #: The runner's last update as the backend knows it.
        self._self_update = SelfUpdate(settings)
        self._update = self._self_update.state()
        #: Whether a new one began that the backend heard nothing of yet.
        self._update_begun = False
        self._running_tasks: dict[str, asyncio.Task[None]] = {}
        self._desktop_lease_task: asyncio.Task[None] | None = None
        self._terminal_sweep_task: asyncio.Task[None] | None = None
        #: One start at a time for each stream id.
        self._stream_starts: weakref.WeakValueDictionary[str, asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )
        self._observation_task: asyncio.Task[None] | None = None
        self._inventory_lock = asyncio.Lock()
        self._cached_heartbeat_workspaces: list[dict[str, Any]] = []
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._delivery_task: asyncio.Task[None] | None = None
        self._metrics_task: asyncio.Task[None] | None = None
        self._system_metrics = SystemMetricsCollector(settings)
        self._desktop_proxy = DesktopProxy(
            DesktopLookups(
                guest_ip=self._desktop_guest_ip, session=self._desktop_session
            ),
            events=self._sio,
            capture_fence=getattr(service, "capture_fence", None),
            displays=QemuDisplays(
                kind=self._desktop_kind, open=self._open_display, file=novnc_file
            ),
            # Each guest frame travels base64-encoded in one event.
            max_frame_bytes=MAX_RAW_BYTES_PER_FRAME,
        )
        self._uploads = UploadTransfers()
        self._requests = RequestLedger()
        #: Running requests of which a copy waits for the end.
        self._waiting_copies: set[str] = set()
        #: Requests that run and cannot go on without this process.
        self._ending_requests: set[asyncio.Task[None]] = set()
        #: Ids of the terminals that are being opened.
        self._starting_terminals: set[str] = set()

    # Desktop lookups resolve the service's desktop manager on every call.

    def _desktop_guest_ip(self, workspace_id: uuid.UUID) -> str:
        """Return the guest address of the workspace's desktop listener."""
        return self._service.desktop.get_desktop_guest_ip(workspace_id)

    def _desktop_session(self, workspace_id: uuid.UUID) -> DesktopSession | None:
        """Return the workspace's current desktop session, if any."""
        return self._service.desktop.get_desktop_session(workspace_id)

    async def _desktop_kind(self, workspace_id: uuid.UUID) -> str:
        """Return who serves the workspace's display (``qemu`` or the guest)."""
        return await self._service.desktop.desktop_kind(workspace_id)

    async def _open_display(self, workspace_id: uuid.UUID) -> DisplayStream:
        """Open the QEMU display of the workspace as a byte stream."""
        return await self._service.desktop.open_display(workspace_id)

    async def _emit(
        self,
        event: protocol.RunnerToBackendEvent[P] | protocol.RunnerToBackendCall[P, Any],
        payload: P,
    ) -> None:
        """Send a catalogue event (or a call without awaiting its ack)."""
        await self._sio.emit(event, payload)

    async def _emit_checked(
        self,
        event: protocol.RunnerToBackendEvent[Any],
        data: object,
    ) -> bool:
        """Send a payload built from service results once it conforms.

        An off-contract payload is logged and not sent (the backend would drop
        it), so periodic reports never stop the loop that sends them.
        """
        try:
            payload = conform(event, data)
        except PayloadContractError:
            logger.exception("realtime_payload_off_contract", event_name=str(event))
            return False
        await self._emit(event, payload)
        return True

    async def _call_backend(
        self, event: protocol.RunnerToBackendCall[P, Any], payload: P
    ) -> JsonObject | None:
        """Call the backend once; None without an answer over this connection."""
        call = asyncio.ensure_future(
            self._sio.call(event, payload, timeout=_CALL_TIMEOUT)
        )
        self._calls.add(call)
        try:
            await asyncio.wait({call})
        finally:
            self._calls.discard(call)
            call.cancel()
        if call.cancelled():
            return None
        try:
            return json_object(call.result())
        except (socketio.exceptions.SocketIOError, asyncio.TimeoutError, OSError):
            return None

    async def _call_until_settled(
        self,
        event: protocol.RunnerToBackendCall[P, Any],
        payload: P,
        wanted: Callable[[], bool],
    ) -> JsonObject | None:
        """Repeat a call until the backend took it or knows its subject is over.

        Nothing else is final: a backend that restarts, is overloaded or away
        for a while gets it again. None once it is not *wanted* any more.
        """
        pause = _FIRST_RETRY
        while wanted():
            reconnected = self._reconnected
            answer = await self._call_backend(event, payload)
            if answer is not None and True in (answer.get("ok"), answer.get("closed")):
                return answer
            try:
                await asyncio.wait_for(reconnected.wait(), pause)
                pause = _FIRST_RETRY
            except asyncio.TimeoutError:
                pause = min(2 * pause, _LONGEST_RETRY)
        return None

    def _connection_ready(self) -> None:
        """Repeat now what waited for a connection."""
        self.reachability = Reachability(connected=True)
        self._connected_at = asyncio.get_running_loop().time()
        self._reconnected.set()
        self._reconnected = asyncio.Event()

    def _connection_lost(self) -> None:
        """Stop waiting for answers that can come no more."""
        self._connection_refused("Connection lost")
        for call in self._calls:
            call.cancel()

    def _connection_refused(self, answer: object) -> None:
        """Remember why there is no connection, in the backend's words if it said it."""
        details = json_object(answer)
        reason = answer if details is None else details.get("message")
        if not isinstance(reason, str) or not reason:
            reason = "Connection refused"
        self.reachability = Reachability(connected=False, error=reason[:200])

    def _on(
        self,
        event: protocol.BackendToRunnerEvent[P] | protocol.BackendToRunnerCall[P, Any],
        handler: Callable[[P], Awaitable[object]],
        refuse: Callable[[object, str], Awaitable[object]] | None = None,
    ) -> None:
        """Handle *event* with its payload checked against the contract on arrival.

        An off-contract payload is logged (field names only) and dropped, or
        answered by *refuse* (raw payload, reason) where the backend waits for
        a correlated reply. A call registered here answers with whatever the
        handler returns (``_on_call`` holds the answer to the ack type).
        """

        async def receive(data: object) -> object:
            try:
                payload = accept(event, data)
            except PayloadContractError as exc:
                logger.warning("realtime_payload_off_contract", error=str(exc))
                return None if refuse is None else await refuse(data, str(exc))
            return await handler(payload)

        self._on_unchecked(event, receive)

    def _on_unchecked(
        self,
        event: protocol.BackendToRunnerEvent[Any]
        | protocol.BackendToRunnerCall[Any, Any],
        receive: Callable[[object], Awaitable[object]],
    ) -> None:
        """Handle *event* with a handler that checks the payload itself."""
        self._sio.on(event, receive)

    def _on_repeated_call(
        self,
        event: protocol.BackendToRunnerCall[P, A],
        handler: Callable[[P], Awaitable[A]],
        refuse: Callable[[object, str], A],
    ) -> None:
        """Answer a call that the backend repeats until it has an answer.

        While the runner leaves nobody answers, so its next process does.
        """

        async def answer(payload: P) -> A:
            if not self._leaving:
                result = await handler(payload)
                if not self._leaving:
                    return result
            return await self._leave_unanswered()

        self._on_call(event, answer, refuse)

    @staticmethod
    async def _leave_unanswered() -> NoReturn:
        """Let a call wait for its answer until the runner has left."""
        while True:
            await asyncio.get_running_loop().create_future()

    def _on_call(
        self,
        event: protocol.BackendToRunnerCall[P, A],
        handler: Callable[[P], Awaitable[A]],
        refuse: Callable[[object, str], A],
    ) -> None:
        """Answer the call *event*; an off-contract payload gets *refuse*'s answer."""

        async def receive(data: object) -> A:
            try:
                payload = accept(event, data)
            except PayloadContractError as exc:
                logger.warning("realtime_payload_off_contract", error=str(exc))
                return refuse(data, str(exc))
            return await handler(payload)

        self._on_unchecked(event, receive)
