"""Socket.IO client to the backend and the state its handlers share."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import aiohttp
import socketio
import structlog
from typing_extensions import Unpack, override

from src.config import RunnerSettings
from src.generated import realtime_runner as protocol
from src.interfaces.base import Interface
from src.interfaces.desktop_proxy import DesktopLookups, DesktopProxy, QemuDisplays
from src.interfaces.file_transfers import UploadTransfers
from src.models import DesktopSession
from src.operations.executor import OperationExecutor
from src.realtime import PayloadContractError, accept, conform
from src.runtime.display_stream import DisplayStream, novnc_file
from src.service import WorkspaceService
from src.services.system_metrics import SystemMetricsCollector

logger = structlog.get_logger(__name__)

P = TypeVar("P")
A = TypeVar("A")
#: A handler of a backend event; Socket.IO passes the payload (and answers
#: calls with the return value).
Handler = Callable[..., Awaitable[object]]
H = TypeVar("H", bound=Handler)

#: Largest Socket.IO message (one WebSocket frame) between runner and backend
#: in either direction, from the realtime contract; larger payloads travel as
#: chunk events. Inbound it is aiohttp's ``max_msg_size`` (Engine.IO clients
#: have no ``max_http_buffer_size``).
SOCKETIO_MAX_FRAME_BYTES = protocol.SOCKETIO_MAX_FRAME_BYTES
#: Raw bytes one message carries as base64 beside its event envelope.
MAX_RAW_BYTES_PER_FRAME = (SOCKETIO_MAX_FRAME_BYTES - 64 * 1024) // 4 * 3


class BoundedPacket(socketio.packet.Packet):
    """Socket.IO packet that refuses to encode beyond the shared frame limit.

    The backend closes a connection on an oversized message, which would drop
    every session of this runner. Encoding raises ``ValueError`` instead, so
    only the emitting request fails and its handler reports the error.
    """

    @override
    def encode(self) -> str | bytes | list[str | bytes]:
        """Encode like python-socketio, then enforce the frame limit."""
        encoded: str | bytes | list[str | bytes] = super().encode()
        protocol.check_frame_size(encoded)
        return encoded


class ReconnectingAsyncClient(socketio.AsyncClient):
    """Socket.IO client whose reconnect loop survives transport failures.

    python-socketio only retries ``ConnectionError``; Engine.IO lets aiohttp
    handshake timeouts and socket errors escape, which kills the reconnect
    task and with it the runner. Normalise them so reconnects keep going.
    """

    @override
    async def connect(
        self, url: str, **options: Unpack[socketio.ConnectOptions]
    ) -> None:
        """Connect, reporting transport failures as ``ConnectionError``."""
        try:
            await super().connect(url, **options)
        except (asyncio.TimeoutError, aiohttp.ClientError, OSError) as exc:
            raise socketio.exceptions.ConnectionError(
                f"Connection error: {type(exc).__name__}"
            ) from exc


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
        self._last_inventory_at = 0.0
        self._running_tasks: dict[str, asyncio.Task[None]] = {}
        self._desktop_lease_task: asyncio.Task[None] | None = None
        self._terminal_sweep_task: asyncio.Task[None] | None = None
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
        self,
        event: protocol.RunnerToBackendCall[P, Any],
        payload: P,
        *,
        ack_timeout: float,
    ) -> object:
        """Send a catalogue call and return the backend's raw acknowledgement."""
        ack: object = await self._sio.call(event, payload, timeout=ack_timeout)
        return ack

    def _on_unchecked(
        self,
        event: protocol.BackendToRunnerEvent[Any]
        | protocol.BackendToRunnerCall[Any, Any],
    ) -> Callable[[H], H]:
        """Register a handler that parses the raw payload itself (being migrated)."""

        def register(handler: H) -> H:
            self._sio.on(event, handler)
            return handler

        return register

    def _on(
        self,
        event: protocol.BackendToRunnerEvent[P],
        handler: Callable[[P], Awaitable[object]],
        refuse: Callable[[object, str], Awaitable[object]] | None = None,
    ) -> None:
        """Handle *event* with its payload checked against the contract on arrival.

        An off-contract payload is logged (field names only) and dropped, or
        answered by *refuse* (raw payload, reason) where the backend waits for
        a correlated reply.
        """

        async def receive(data: object) -> object:
            try:
                payload = accept(event, data)
            except PayloadContractError as exc:
                logger.warning("realtime_payload_off_contract", error=str(exc))
                return None if refuse is None else await refuse(data, str(exc))
            return await handler(payload)

        self._sio.on(event, receive)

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

        self._sio.on(event, receive)
