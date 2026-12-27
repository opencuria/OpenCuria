"""Real loopback Socket.IO outages with the production runner service/executor."""

from __future__ import annotations

import asyncio
import socket
import uuid
from dataclasses import dataclass, field

import pytest
import socketio
from aiohttp import web
from typing_extensions import Unpack, override

from src.config import RunnerSettings
from src.interfaces.websocket.interface import WebSocketInterface
from src.runtime.base import (
    GuestCommand,
    RuntimeInventory,
    RuntimeWorkspaceInfo,
    WorkspaceConfig,
)
from src.runtime.json_values import JsonObject
from src.service import WorkspaceService
from src.services.operation_journal import Journal
from tests.support.interface import OPERATION, command, make_interface
from tests.support.runtime import FakeRuntime
from tests.support.waiting import eventually


class LocalRuntime(FakeRuntime):
    """Isolated guest substitute; lifecycle orchestration uses real managers."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0
        self.workspace_id = ""

    @override
    async def create_workspace(self, config: WorkspaceConfig) -> str:
        self.calls += 1
        self.entered.set()
        await self.release.wait()
        self.workspace_id = config.workspace_id
        return self.workspace_id

    @override
    async def list_workspaces(self) -> list[RuntimeWorkspaceInfo]:
        if not self.workspace_id:
            return []
        return [RuntimeWorkspaceInfo(self.workspace_id, self.workspace_id, "running")]

    async def workspace_incarnation(
        self, workspace_id: str
    ) -> tuple[JsonObject, str] | None:
        if workspace_id != self.workspace_id:
            return None
        return {"domain_uuid": "isolated-test-domain"}, "running"

    @override
    async def inventory(self) -> RuntimeInventory:
        return RuntimeInventory(complete=True)

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        # Exercise the real credential manager's empty-secret scrub operation.
        assert instance_id == self.workspace_id
        return 0, ""


@dataclass
class _Signals:
    """Transport events the test waits for, observed on the real client."""

    initial_failure: asyncio.Event = field(default_factory=asyncio.Event)
    disconnected: asyncio.Event = field(default_factory=asyncio.Event)
    acknowledged: asyncio.Event = field(default_factory=asyncio.Event)


def _observe(interface: WebSocketInterface) -> _Signals:
    """Wrap the client's connect, disconnect and ACK handling with signals."""
    signals = _Signals()
    sio = interface._sio
    original_connect = sio.connect

    async def connect(url: str, **options: Unpack[socketio.ConnectOptions]) -> None:
        try:
            await original_connect(url, **options)
        except socketio.exceptions.ConnectionError:
            signals.initial_failure.set()
            raise

    sio.connect = connect
    original_disconnect = sio.handlers["/"]["disconnect"]
    original_ack = interface._operations.acknowledge

    async def on_disconnect(*args: object) -> None:
        await original_disconnect()
        signals.disconnected.set()

    async def on_ack(data: JsonObject) -> None:
        await original_ack(data)
        signals.acknowledged.set()

    sio.on("disconnect", on_disconnect)
    sio.on("operation:ack", on_ack)
    return signals


class _Backend:
    """A loopback Socket.IO backend that persists results idempotently."""

    def __init__(self, port: int, socketio_path: str) -> None:
        self.port = port
        self.socketio_path = socketio_path
        self.registered: asyncio.Queue[str] = asyncio.Queue()
        self.applied: dict[str, JsonObject] = {}
        self.received: list[JsonObject] = []
        self._servers: list[tuple[socketio.AsyncServer, web.AppRunner]] = []

    async def start(self) -> socketio.AsyncServer:
        server = socketio.AsyncServer(async_mode="aiohttp")

        @server.on("runner:register")
        async def register(sid: str, data: object) -> None:
            await self.registered.put(sid)

        @server.on("operation:result")
        async def result(sid: str, envelope: JsonObject) -> None:
            await self._result(server, sid, envelope)

        app = web.Application()
        server.attach(app, socketio_path=self.socketio_path)
        runner = web.AppRunner(app, shutdown_timeout=1)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", self.port).start()
        self._servers.append((server, runner))
        return server

    async def _result(
        self, server: socketio.AsyncServer, sid: str, envelope: JsonObject
    ) -> None:
        self.received.append(envelope)
        data = envelope["data"]
        # Backend persistence is idempotent even if ACK and replay overlap.
        self.applied.setdefault(data["operation_id"], envelope)
        keys = ("operation_id", "attempt", "target", "runner_id")
        await server.emit("operation:ack", {key: data[key] for key in keys}, to=sid)

    async def stop(self) -> None:
        server, runner = self._servers.pop()
        if server.eio.sockets:
            await server.eio.disconnect()
        await server.shutdown()
        await runner.cleanup()

    async def close(self) -> None:
        """Stop every server still running (each start listens on the port)."""
        while self._servers:
            await self.stop()


def _free_port() -> int:
    """Return a loopback port nothing listens on (yet)."""
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        return reservation.getsockname()[1]


def _client(runtime: LocalRuntime, port: int, state_dir: str) -> WebSocketInterface:
    """Build the production client with short ticks."""
    settings = RunnerSettings(
        backend_url=f"http://127.0.0.1:{port}",
        state_dir=state_dir,
        inventory_interval=3600,
    )
    # Short ticks keep the integration test bounded without replacing clocks or
    # bypassing actual network connection/reconnection behavior.
    settings.heartbeat_interval = 0.05
    settings.desktop_lease_interval = 0.05
    return make_interface(WorkspaceService(runtime, settings), settings)


async def _pending(interface: WebSocketInterface) -> list[tuple[str, JsonObject]]:
    journal = interface._operations.journal
    return await journal.call(journal.pending)


@pytest.mark.asyncio
async def test_wire_outage_keeps_lifecycle_and_replays_durable_terminal_once(tmp_path):
    """Startup outage, duplicate delivery, server restart and durable result ACK."""
    port = _free_port()
    runtime = LocalRuntime()
    interface = _client(runtime, port, str(tmp_path))
    signals = _observe(interface)
    backend = _Backend(port, interface._settings.socketio_path)
    workspace_id = str(uuid.uuid4())
    payload = {
        "task_id": "wire-create",
        "operation_id": "wire-create",
        "attempt": 1,
        "runner_id": "isolated-runner",
        "target": workspace_id,
        "workspace_id": workspace_id,
        "base_image_path": "/isolated-test/base.qcow2",
    }
    running = asyncio.create_task(interface.start())
    try:
        # The first attempt really targets an unopened loopback TCP port.
        await asyncio.wait_for(signals.initial_failure.wait(), 5)
        server = await backend.start()
        sid = await asyncio.wait_for(backend.registered.get(), 8)
        await server.emit("task:create_workspace", payload, to=sid)
        await asyncio.wait_for(runtime.entered.wait(), 5)
        await server.emit("task:create_workspace", payload, to=sid)
        await backend.stop()
        await asyncio.wait_for(signals.disconnected.wait(), 5)
        assert interface._operations.running

        runtime.release.set()
        await asyncio.wait_for(
            asyncio.gather(*list(interface._operations.running.values())), 5
        )
        pending = await _pending(interface)
        assert [event for event, _ in pending] == ["workspace:created"]
        assert backend.applied == {}
        assert runtime.calls == 1

        await backend.start()
        await asyncio.wait_for(backend.registered.get(), 8)
        await asyncio.wait_for(signals.acknowledged.wait(), 5)
        assert await _pending(interface) == []
        assert list(backend.applied) == ["wire-create"]
        assert all(item["event"] == "workspace:created" for item in backend.received)
        assert backend.applied["wire-create"]["data"]["execution_finished"] is True
        assert runtime.calls == 1
    finally:
        runtime.release.set()
        await interface.stop()
        await asyncio.wait_for(running, 5)
        await backend.close()


@pytest.mark.parametrize("backend_there", [True, False])
async def test_a_cancelled_start_leaves_the_connection_to_the_stop(
    tmp_path, backend_there: bool
) -> None:
    """The entry point cancels the start on a signal, then stops in order."""
    port = _free_port()
    interface = _client(LocalRuntime(), port, str(tmp_path))
    backend = _Backend(port, interface._settings.socketio_path)
    await backend.start()
    running = asyncio.create_task(interface.start())
    try:
        await asyncio.wait_for(backend.registered.get(), 8)
        session = interface._sio.eio.http
        if not backend_there:
            signals = _observe(interface)
            await backend.stop()
            await asyncio.wait_for(signals.disconnected.wait(), 5)
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        assert interface._sio.connected is backend_there

        await asyncio.wait_for(interface.stop(), 5)

        assert running.cancelled()
        assert (interface._sio.connected, session.closed) == (False, True)
    finally:
        await backend.close()
        interface._operations.journal.close()


async def test_what_a_kill_interrupted_is_settled_before_the_backend_is_there(
    tmp_path,
) -> None:
    killed = Journal(str(tmp_path), defer_recovery=True)
    killed.begin("task:remove_workspace", command())
    killed.close()

    port = _free_port()
    interface = _client(LocalRuntime(), port, str(tmp_path))
    backend = _Backend(port, interface._settings.socketio_path)
    signals = _observe(interface)
    running = asyncio.create_task(interface.start())
    try:
        journal = interface._operations.journal
        await eventually(lambda: journal.unfinished() == [], timeout=10)
        assert not interface._sio.connected
        [(event, result)] = await _pending(interface)
        assert (event, result["diagnostic_code"]) == ("workspace:error", "interrupted")

        await backend.start()
        await asyncio.wait_for(signals.acknowledged.wait(), 10)
        assert list(backend.applied) == [OPERATION]
        assert await _pending(interface) == []
    finally:
        await interface.stop()
        await asyncio.wait_for(running, 5)
        await backend.close()
