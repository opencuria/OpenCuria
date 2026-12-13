"""Runner side of the backend connection: lifecycle, health and inventory."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable, Coroutine
from functools import partial
from typing import Any

import aiohttp
import socketio
import structlog

from src.config import RunnerSettings
from src.generated import realtime_runner as protocol
from src.operations.executor import COMMANDS, OperationExecutor
from src.service import WorkspaceService

from .desktop import DesktopHandlers
from .files import FileHandlers
from .git import GitHandlers
from .harness import HarnessHandlers
from .streams import StreamHandlers
from .terminals import TerminalHandlers

logger = structlog.get_logger(__name__)


def _running(
    task: asyncio.Task[None] | None, loop: Callable[[], Coroutine[Any, Any, None]]
) -> asyncio.Task[None]:
    """Return *task* while it runs, otherwise a new task running *loop*."""
    if task is None or task.done():
        return asyncio.create_task(loop())
    return task


class WebSocketInterface(
    TerminalHandlers,
    DesktopHandlers,
    StreamHandlers,
    HarnessHandlers,
    FileHandlers,
    GitHandlers,
):
    """python-socketio async client that bridges backend and service."""

    def __init__(
        self,
        service: WorkspaceService,
        settings: RunnerSettings,
        operations: OperationExecutor,
        *,
        sio: socketio.AsyncClient,
        inventory_epoch: str,
    ) -> None:
        super().__init__(
            service, settings, operations, sio=sio, inventory_epoch=inventory_epoch
        )
        terminals = getattr(self._service, "terminal_manager", None)
        if terminals is not None:
            terminals.on_closed = self._emit_terminal_closed
        self._setup_handlers()
        desktop = getattr(self._service, "desktop", None)
        self._desktop_epoch = getattr(desktop, "epoch", self._inventory_epoch)

    async def _send_inventory(self) -> None:
        async with self._inventory_lock:
            await self._collect_inventory()

    async def _collect_inventory(self) -> None:
        """Full scans have their own monotonic sequence; heartbeats are not scans."""
        collector = getattr(self._service, "inventory_for_runner", None)
        scan: dict[str, object] = (
            await collector()
            if collector
            else {
                "schema_version": 1,
                "complete": False,
                "runtimes": [],
                "errors": ["Inventory unsupported"],
            }
        )
        self._inventory_sequence += 1
        snapshot = {
            **scan,
            "inventory_epoch": self._inventory_epoch,
            "inventory_sequence": self._inventory_sequence,
        }
        self._last_inventory_at = time.monotonic()
        if self._sio.connected:
            await self._emit_checked(protocol.RUNNER_INVENTORY, snapshot)

    # -- heartbeat -------------------------------------------------------------

    async def _heartbeat_loop(
        self, initial_workspaces: list[dict[str, Any]] | None = None
    ) -> None:
        """Transport health never awaits runtime scans, guest probes or recovery."""
        if initial_workspaces is not None:
            self._cached_heartbeat_workspaces = initial_workspaces
        while True:
            try:
                if self._sio.connected:
                    await self._emit_checked(
                        protocol.RUNNER_HEARTBEAT,
                        {
                            "workspaces": self._cached_heartbeat_workspaces,
                            "workspace_states_observed": False,
                            "snapshot_complete": False,
                            "inventory_epoch": self._inventory_epoch,
                            "desktop_epoch": self._desktop_epoch,
                            "inventory_sequence": self._inventory_sequence,
                        },
                    )
                    await self._operations.heartbeat()
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("heartbeat_failed")
            await asyncio.sleep(self._settings.heartbeat_interval)

    async def _delivery_loop(self) -> None:
        """Retry durable results independently of runtime scans and health ticks."""
        while True:
            try:
                if self._sio.connected:
                    await self._operations.replay(recover=False)
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("operation_delivery_failed")
            await asyncio.sleep(self._settings.heartbeat_interval)

    async def _observation_loop(self) -> None:
        """Collect slow observations separately from transport health."""
        while True:
            try:
                await self._observe()
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("observation_failed")
            await asyncio.sleep(self._settings.heartbeat_interval)

    async def _observe(self) -> None:
        """Sync the registry, desktops and credentials; report what was seen."""
        await self._service.registry.sync_from_runtime()
        await self._recover_desktops()
        await self._service.refresh_credential_presence()
        workspaces = await self._service.registry.get_workspace_heartbeat_statuses()
        self._cached_heartbeat_workspaces = workspaces
        if self._sio.connected:
            await self._report_observed_workspaces(workspaces)
            await self._operations.replay()
        if (
            time.monotonic() - self._last_inventory_at
            >= self._settings.inventory_interval
        ):
            await self._send_inventory()

    async def _recover_desktops(self) -> None:
        """Recover desktop sessions from the runtime; announce changed ones."""
        desktop = getattr(self._service, "desktop", None)
        previous_desktops = (
            {
                workspace_id: (
                    desktop.get_desktop_session(workspace_id),
                    self._desktop_lifecycle_payload(workspace_id),
                )
                for workspace_id in self._service.registry.cached_workspaces()
            }
            if desktop is not None
            else {}
        )
        await self._service.recover_desktop_sessions_from_runtime()
        for workspace_id, (before, previous) in previous_desktops.items():
            current = self._desktop_lifecycle_payload(workspace_id)
            if previous != current and self._sio.connected:
                await self._announce_observed_change(workspace_id, before, current)

    async def _report_observed_workspaces(
        self, workspaces: list[dict[str, Any]]
    ) -> None:
        """Send observed workspace states and each live desktop process."""
        await self._emit_checked(
            protocol.RUNNER_HEARTBEAT,
            {
                "workspaces": workspaces,
                "workspace_states_observed": True,
                "snapshot_complete": False,
                "desktop_epoch": self._desktop_epoch,
            },
        )
        for workspace in workspaces:
            desktop = workspace.get("desktop")
            if desktop:
                await self._emit_checked(
                    protocol.DESKTOP_PROCESS,
                    {"workspace_id": workspace["workspace_id"], **desktop},
                )

    # -- system metrics loop ---------------------------------------------------

    async def _metrics_loop(self) -> None:
        """Collect host system metrics every 60 s and emit to backend."""
        self._system_metrics.prime_cpu_sample()

        while True:
            try:
                await asyncio.sleep(60)
                if not self._sio.connected:
                    continue

                payload = await self._system_metrics.collect(
                    self._service.registry.get_vm_metrics
                )
                if not await self._emit_checked(
                    protocol.RUNNER_SYSTEM_METRICS, payload
                ):
                    continue
                logger.debug(
                    "system_metrics_sent",
                    cpu=payload["cpu_usage_percent"],
                    ram_used=payload["ram_used_bytes"],
                    disk_used=payload["disk_used_bytes"],
                    disk_path=self._system_metrics.disk_usage_path,
                    vm_count=len(payload["vm_metrics"]),
                )
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("metrics_loop_failed")

    def _setup_handlers(self) -> None:
        sio = self._sio

        # Register command entry points once, before delivery. The executor owns
        # admission/effects/results; Socket.IO owns only inbound/outbound delivery.
        # An off-contract command or identity is logged and gets no answer: the
        # backend treats it like a lost delivery and inspects the operation.
        for event in COMMANDS:
            self._on(event, partial(self._dispatch, event))
        operations = self._operations
        self._on(protocol.OPERATION_ACK, lambda ack: operations.acknowledge(dict(ack)))
        self._on(protocol.OPERATION_INSPECT, lambda ask: operations.inspect(dict(ask)))
        self._on(protocol.OPERATION_SEAL, lambda seal: operations.seal(dict(seal)))
        self._on(
            protocol.OPERATION_INSPECT_REQUEST,
            lambda ask: operations.inspect_request(dict(ask)),
        )
        self._on(protocol.INVENTORY_REFRESH, self._on_inventory_refresh)

        @sio.event
        async def connect() -> None:
            await self._connected()

        @sio.event
        async def disconnect() -> None:
            await self._disconnected()

        @sio.event
        async def connect_error(data: object) -> None:
            logger.error("websocket_connect_error", data=data)

        self._register_terminal_handlers()
        self._register_desktop_handlers()
        self._register_stream_handlers()
        self._register_harness_handlers()
        self._register_file_handlers()
        self._register_git_handlers()

    async def _dispatch(
        self, event: str, data: protocol.LifecycleCommand
    ) -> dict[str, Any] | None:
        return await self._operations.execute(event, dict(data))

    async def _on_inventory_refresh(self, _request: protocol.InventoryRefresh) -> None:
        await self._send_inventory()

    async def _connected(self) -> None:
        """Register immediately on reconnect; cached state is not fresh evidence."""
        logger.info("websocket_connected", url=self._settings.backend_url)
        await self._emit(
            protocol.RUNNER_REGISTER,
            {
                "status": "ready",
                "inventory_epoch": self._inventory_epoch,
                "desktop_leases": {"epoch": self._desktop_epoch},
            },
        )
        self._heartbeat_task = _running(self._heartbeat_task, self._heartbeat_loop)
        self._delivery_task = _running(self._delivery_task, self._delivery_loop)
        self._observation_task = _running(
            self._observation_task, self._observation_loop
        )
        if getattr(self._service, "configure_desktop_leases", None) is not None:
            self._desktop_lease_task = _running(
                self._desktop_lease_task, self._desktop_lease_loop
            )
        self._terminal_sweep_task = _running(
            self._terminal_sweep_task, self._terminal_sweep_loop
        )
        self._metrics_task = _running(self._metrics_task, self._metrics_loop)

    async def _disconnected(self) -> None:
        """Stop the metrics loop and drop tunnels and uploads of the connection.

        Connection loss is not runtime shutdown authority. Keep lifecycle
        handlers and execution streams alive; journal results for replay.
        Continue offline inventory collection; never infer absent resources
        from transport disconnect. Reconnect reuses this scan loop.
        """
        logger.warning("websocket_disconnected")
        if self._metrics_task and not self._metrics_task.done():
            self._metrics_task.cancel()
        self._metrics_task = None
        await self._desktop_proxy.close_all()
        # Backend waiters are gone after reconnect; partial uploads expire
        # with this connection rather than being reused by new requests.
        self._uploads.clear()

    async def start(self) -> None:
        """Keep connecting through startup outages and failed reconnect loops."""
        headers = {"Authorization": f"Bearer {self._settings.api_token}"}
        url = self._settings.backend_url
        auth = {"token": self._settings.api_token} if self._settings.api_token else None

        logger.info(
            "websocket_connecting",
            url=self._settings.backend_url,
        )

        retry_delay = 2
        while not self._stopping.is_set():
            try:
                if not self._sio.connected:
                    await self._sio.connect(
                        url,
                        headers=headers,
                        auth=auth,
                        transports=["websocket"],
                        socketio_path=self._settings.socketio_path,
                    )
                retry_delay = 2
                await self._sio.wait()
            except (
                socketio.exceptions.ConnectionError,
                asyncio.TimeoutError,
                aiohttp.ClientError,
                OSError,
            ) as exc:
                logger.warning(
                    "websocket_retrying",
                    error_type=type(exc).__name__,
                    retry_delay=retry_delay,
                )
            if not self._stopping.is_set():
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._stopping.wait(), retry_delay)
                retry_delay = min(retry_delay * 2, 30)

    async def stop(self) -> None:
        """Cancel running tasks, stop heartbeat and metrics loop, and disconnect."""
        self._stopping.set()
        # Runtime effects in executor threads are not cancellable. Wait for
        # lifecycle completion/journal fsync instead of announcing interruption.
        await self._operations.drain()

        if self._desktop_lease_task is not None:
            self._desktop_lease_task.cancel()
            await asyncio.gather(self._desktop_lease_task, return_exceptions=True)
            self._desktop_lease_task = None
        try:
            await asyncio.wait_for(
                self._service.streams.close_all_streams(reason="runner_shutdown"),
                self._settings.stream_shutdown_timeout,
            )
        except Exception:
            # Durable closing ownership remains protective for the next retry.
            # A timeout is not evidence of guest-side process termination.
            logger.warning("stream_shutdown_unconfirmed", exc_info=True)
        maintenance = [
            task
            for task in (
                self._heartbeat_task,
                self._delivery_task,
                self._observation_task,
                self._metrics_task,
                self._terminal_sweep_task,
            )
            if task is not None
        ]
        for task in maintenance:
            task.cancel()
        await asyncio.gather(*maintenance, return_exceptions=True)

        running_tasks = list(self._running_tasks.items())
        for task_id, task in running_tasks:
            task.cancel()
            logger.info("task_cancelled", task_id=task_id)
        self._running_tasks.clear()
        await asyncio.gather(
            *(task for _, task in running_tasks), return_exceptions=True
        )

        # shutdown also aborts an offline reconnect task; disconnect releases
        # the HTTP session after an initial handshake that never connected.
        await self._sio.shutdown()
        await self._sio.disconnect()
