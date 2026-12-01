"""Socket.IO client to the backend and the state its handlers share."""

from __future__ import annotations

import asyncio

import aiohttp
import socketio

from src.config import RunnerSettings
from src.interfaces.base import Interface
from src.interfaces.desktop_proxy import DesktopProxy
from src.interfaces.file_transfers import UploadTransfers
from src.operations.executor import OperationExecutor
from src.runtime.display_stream import novnc_file
from src.service import WorkspaceService
from src.services.system_metrics import SystemMetricsCollector

#: Largest Socket.IO message (one WebSocket frame) between runner and backend
#: in either direction. Must match ``SOCKETIO_MAX_FRAME_BYTES`` in
#: ``backend/common/realtime.py`` (Engine.IO buffer, Uvicorn ``--ws-max-size``);
#: larger payloads travel as chunk events. Inbound it is aiohttp's
#: ``max_msg_size`` (Engine.IO clients have no ``max_http_buffer_size``).
SOCKETIO_MAX_FRAME_BYTES = 16 * 1024 * 1024
#: Raw bytes one message carries as base64 beside its event envelope.
MAX_RAW_BYTES_PER_FRAME = (SOCKETIO_MAX_FRAME_BYTES - 64 * 1024) // 4 * 3


class BoundedPacket(socketio.packet.Packet):
    """Socket.IO packet that refuses to encode beyond the shared frame limit.

    The backend closes a connection on an oversized message, which would drop
    every session of this runner. Encoding raises ``ValueError`` instead, so
    only the emitting request fails and its handler reports the error.
    """

    def encode(self):  # type: ignore[no-untyped-def]
        """Encode like python-socketio, then enforce the frame limit."""
        encoded = super().encode()
        for frame in encoded if isinstance(encoded, list) else [encoded]:
            size = len(frame)
            if isinstance(frame, str) and 4 * size >= SOCKETIO_MAX_FRAME_BYTES:
                size = len(frame.encode())  # only large frames need exact bytes
            # Engine.IO prefixes text messages with a one-byte packet type.
            if size + 1 > SOCKETIO_MAX_FRAME_BYTES:
                raise ValueError(
                    f"Socket.IO message of {size} bytes exceeds the "
                    f"{SOCKETIO_MAX_FRAME_BYTES} byte frame limit"
                )
        return encoded


class ReconnectingAsyncClient(socketio.AsyncClient):
    """Socket.IO client whose reconnect loop survives transport failures.

    python-socketio only retries ``ConnectionError``; Engine.IO lets aiohttp
    handshake timeouts and socket errors escape, which kills the reconnect
    task and with it the runner. Normalise them so reconnects keep going.
    """

    async def connect(self, *args, **kwargs):  # type: ignore[override]
        """Connect, reporting transport failures as ``ConnectionError``."""
        try:
            return await super().connect(*args, **kwargs)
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
        self._inventory_sequence = 0
        self._stopping = asyncio.Event()
        self._last_inventory_at = 0.0
        self._running_tasks: dict[str, asyncio.Task] = {}  # type: ignore[type-arg]
        self._desktop_lease_task: asyncio.Task | None = None
        self._terminal_sweep_task: asyncio.Task | None = None
        self._observation_task: asyncio.Task | None = None
        self._inventory_lock = asyncio.Lock()
        self._cached_heartbeat_workspaces: list[dict] = []
        self._heartbeat_task: asyncio.Task | None = None  # type: ignore[type-arg]
        self._delivery_task: asyncio.Task | None = None
        self._metrics_task: asyncio.Task | None = None  # type: ignore[type-arg]
        self._system_metrics = SystemMetricsCollector(settings)
        self._desktop_proxy = DesktopProxy(
            get_guest_ip=lambda workspace_id: service.desktop.get_desktop_guest_ip(
                workspace_id
            ),
            get_session=lambda workspace_id: service.desktop.get_desktop_session(
                workspace_id
            ),
            events=self._sio,
            capture_fence=getattr(service, "capture_fence", None),
            desktop_kind=lambda workspace_id: service.desktop.desktop_kind(
                workspace_id
            ),
            open_display=lambda workspace_id: service.desktop.open_display(
                workspace_id
            ),
            display_file=novnc_file,
            # Each guest frame travels base64-encoded in one event.
            max_frame_bytes=MAX_RAW_BYTES_PER_FRAME,
        )
        self._uploads = UploadTransfers()
