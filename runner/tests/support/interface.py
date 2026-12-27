"""In-memory transport adapters and operation command factories."""

from __future__ import annotations

import uuid
from functools import partial
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

from src.application import RunnerApplication
from src.interfaces.websocket.interface import WebSocketInterface
from src.models import (
    DesktopSession,
    WorkspaceCreation,
    WorkspaceCredentials,
    WorkspaceSetup,
)
from src.operations.commands import CommandResult
from src.operations.executor import COMMANDS, OperationExecutor
from src.runtime.json_values import JsonObject
from src.services.operation_journal import Journal
from src.services.sessions.streams.adoption import AdoptedStreams

WORKSPACE = str(uuid.UUID(int=101))
OPERATION = str(uuid.UUID(int=102))


def command(operation_id: str = OPERATION, target: str = WORKSPACE) -> dict[str, Any]:
    """Return the envelope the backend sends for one durable operation."""
    return {
        "operation_id": operation_id,
        "task_id": operation_id,
        "target": target,
        "runner_id": "runner",
        "attempt": 1,
        "workspace_id": target,
    }


def snapshot(
    state: str | None = None, *, workspace_id: str = WORKSPACE, complete: bool = True
) -> JsonObject:
    """Return a runner inventory with at most one workspace resource."""
    resources: list[JsonObject] = []
    if state is not None:
        resources.append(
            {
                "kind": "workspace",
                "state": state,
                "metadata": {"workspace_id": workspace_id},
            }
        )
    return {"complete": complete, "runtimes": [{"resources": resources}]}


class Socket:
    """Socket.IO stand-in that records handlers and emits."""

    def __init__(self, handler=None) -> None:
        self.handlers: dict[str, dict[str, Any]] = {
            "/": {event: handler or AsyncMock() for event in COMMANDS}
        }
        self.emit = AsyncMock()

    def on(self, event, handler) -> None:
        self.handlers["/"][event] = handler


class _HandlerCommands:
    """Command port that runs the transport's registered handler per event."""

    def __init__(self, handlers: dict[str, Any]) -> None:
        self._handlers = handlers

    async def execute(self, event: str, data: dict[str, Any]) -> CommandResult:
        return await self._handlers[event](data)


def make_executor(socket, journal, reconciler=None, observer=None) -> OperationExecutor:
    """Wire fake transport callbacks and typed handlers without modifying emit."""
    executor = OperationExecutor(
        journal,
        _HandlerCommands(dict(socket.handlers["/"])),
        socket.emit,
        observer=observer,
        is_connected=lambda: getattr(socket, "connected", True),
    )
    if reconciler is not None:
        executor.reconciler = reconciler
    for event in COMMANDS:
        socket.on(event, partial(executor.execute, event))
    socket.on("operation:ack", executor.acknowledge)
    socket.on("operation:inspect", executor.inspect)
    socket.on("operation:seal", executor.seal)
    socket.on("operation:inspect_request", executor.inspect_request)
    return executor


def executor_for(tmp_path, observation=None, handler=None):
    """Executor over a fresh journal whose observer reports *observation*."""
    observer = SimpleNamespace(
        inventory_for_runner=AsyncMock(return_value=observation or snapshot())
    )
    socket = Socket(handler)
    journal = Journal(str(tmp_path), defer_recovery=True)
    return make_executor(socket, journal, observer=observer), socket, observer


def journaled(
    journal: Journal, operation_id: str = OPERATION
) -> tuple[str | None, JsonObject | None]:
    """Return the event and result journaled for an operation (it must exist)."""
    record = journal.lookup(operation_id)
    assert record is not None
    return record[1], record[2]


def journaled_result(journal: Journal, operation_id: str = OPERATION) -> JsonObject:
    """Return the result journaled for an operation (it must have one)."""
    result = journaled(journal, operation_id)[1]
    assert result is not None
    return result


def make_interface(service, settings) -> WebSocketInterface:
    """Construct the same application graph used by the runner entry point."""
    return RunnerApplication(service, settings).interface


class FakeWorkspaceService:
    """Workspace service double for transport tests (desktop leases simulated)."""

    def __init__(self) -> None:
        self.registry = SimpleNamespace(
            cached_workspaces=Mock(return_value={}),
            sync_from_runtime=AsyncMock(),
            get_workspace_heartbeat_statuses=AsyncMock(return_value=[]),
        )
        self.lifecycle = SimpleNamespace(
            create_workspace=AsyncMock(side_effect=self._create_workspace),
            inject_credentials=AsyncMock(side_effect=self._inject_credentials),
        )
        self.recover_desktop_sessions_from_runtime = AsyncMock()
        self.refresh_credential_presence = AsyncMock()
        self.inventory_for_runner = AsyncMock(
            side_effect=AssertionError("no inventory scan in this test")
        )
        self.stop_inspections = Mock()
        # WebSocket terminal and image handlers call the managers directly.
        self.terminal_manager = AsyncMock(hold_output=Mock(), repeat_output=Mock())
        self.terminal_manager.adopt_terminals.return_value = []
        self.images = AsyncMock()
        self.images.create_workspace_from_image_instance = AsyncMock(
            side_effect=self._create_workspace_from_image_instance
        )
        self.streams = SimpleNamespace(
            adopt_streams=AsyncMock(return_value=AdoptedStreams([], [])),
            detach_all=AsyncMock(),
        )
        self.harness = SimpleNamespace(
            adopt_commands=AsyncMock(return_value=[]), detach=AsyncMock()
        )
        # WebSocket desktop handlers use the manager directly, as the real
        # WorkspaceService composition does.
        self.desktop = self._FakeDesktop()

    class _FakeDesktop:
        def __init__(self) -> None:
            self.epoch = "runner-desktop-epoch"
            self.sessions: dict[uuid.UUID, DesktopSession] = {}
            self.desktop_action = AsyncMock(side_effect=self._desktop_action)
            self.detach = AsyncMock()

        async def _desktop_action(self, workspace_id, action, args=None):
            args = args or {}
            session = self.sessions.get(workspace_id)
            generation = getattr(session, "generation", 0)
            if action == "hold":
                generation += 1
                session = DesktopSession(
                    workspace_id,
                    "instance",
                    viewer_held=args.get("kind") == "viewer",
                    generation=generation,
                )
                self.sessions[workspace_id] = session
                return {
                    "ok": True,
                    "port": session.port,
                    "viewer": session.viewer_held,
                    "computer_use": False,
                    "mcp": False,
                    "holder_count": int(session.viewer_held),
                    "generation": generation,
                    "epoch": self.epoch,
                }
            if action == "release":
                if session is not None and args.get("kind") == "viewer":
                    session.viewer_held = False
                process_alive = bool(
                    session and (session.viewer_held or session.computeruse_run_ids)
                )
                if not process_alive:
                    self.sessions.pop(workspace_id, None)
                viewer = bool(session and session.viewer_held)
                computer_use = bool(session and session.computeruse_run_ids)
                return {
                    "ok": True,
                    "stopped": not process_alive,
                    "process_alive": process_alive,
                    "viewer": viewer,
                    "viewer_held": viewer,
                    "computer_use": computer_use,
                    "computer_use_active": computer_use,
                    "mcp": False,
                    "holder_count": int(viewer) + int(computer_use),
                    "generation": generation,
                    "epoch": self.epoch,
                }
            raise AssertionError(f"Unexpected desktop action in task handler: {action}")

        def get_desktop_generation(self, workspace_id: uuid.UUID) -> int:
            return getattr(self.get_desktop_session(workspace_id), "generation", 0)

        def get_desktop_guest_ip(self, workspace_id: uuid.UUID) -> str:
            return "127.0.0.1"

        def get_desktop_network_name(self, workspace_id: uuid.UUID) -> str:
            return "workspace-net"

        def get_desktop_session(self, workspace_id: uuid.UUID) -> DesktopSession | None:
            return self.sessions.get(workspace_id)

        def get_desktop_state_payload(
            self, workspace_id: uuid.UUID
        ) -> dict[str, object] | None:
            session = self.get_desktop_session(workspace_id)
            if session is None:
                return None
            return {
                "workspace_id": str(workspace_id),
                "port": session.port,
                "guest_ip": self.get_desktop_guest_ip(workspace_id),
                "viewer": session.viewer_held,
                "computer_use": bool(session.computeruse_run_ids),
                "mcp": False,
                "holder_count": int(session.viewer_held)
                + len(session.computeruse_run_ids),
                "generation": session.generation,
                "epoch": self.epoch,
            }

    async def _create_workspace_from_image_instance(
        self, image_ref: str, new_workspace_id: uuid.UUID, setup: WorkspaceSetup
    ) -> tuple[uuid.UUID, bool]:
        return new_workspace_id, not setup.credentials.empty

    async def _create_workspace(
        self, workspace_id: uuid.UUID, request: WorkspaceCreation
    ) -> tuple[uuid.UUID, bool]:
        return workspace_id, not request.setup.credentials.empty

    async def _inject_credentials(
        self, workspace_id: uuid.UUID, credentials: WorkspaceCredentials
    ) -> bool:
        return not credentials.empty


class ProxyEvents:
    """Desktop proxy transport double: connection state and recorded emits."""

    def __init__(self, *, connected: bool = True, emit: AsyncMock | None = None):
        self.connected = connected
        self.emit = emit or AsyncMock()
