"""An API process, a runner with terminals and the clients of their users."""

from __future__ import annotations

import asyncio
import base64
import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.accounts.models import User
from apps.runners.enums import RunnerStatus
from apps.runners.exceptions import RunnerCallTimeoutError, RunnerOfflineError
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Task, Workspace
from apps.runners.realtime import frontend_socket
from apps.runners.services.composition import RunnerService
from common import realtime
from common.generated import realtime_runner as runner_events
from tests.apps.harness.support.helpers import poll_until
from tests.support.socketio_clients import SharedEvents, SocketIoClient

CAPABILITIES = ["requests.replay", "streams.resume", "terminals.attach"]


@dataclass
class _Terminal:
    workspace_id: str
    owner: str | None
    output: bytes = b""
    sent: int = 0


class TerminalRunner:
    """The runner of a workspace, as its transport sees it.

    It keeps terminals over everything that happens to the API process and
    answers ``terminal:attach`` like ``runner/src/services/sessions/terminals``.
    """

    def __init__(self, runner: Runner) -> None:
        self.id = str(runner.id)
        self.resumes = True
        self.terminals: dict[str, _Terminal] = {}
        self.received: list[tuple[str, dict[str, Any]]] = []
        #: Raised instead of an answer to the next calls.
        self.failure: Exception | None = None
        #: The connection is dead, and nobody has noticed yet.
        self.dead = False

    async def emit_to_runner(
        self, runner: Runner, event: str, data: dict[str, Any]
    ) -> None:
        if not runner.sid:
            raise RunnerOfflineError(self.id)
        assert str(runner.id) == self.id
        self.received.append((str(event), data))

    async def deliver(
        self, runner: Runner, event: str, data: dict[str, Any], *, ack_timeout: float
    ) -> None:
        if self.dead:
            # Long enough for more to be typed.
            await asyncio.sleep(0.1)
            raise RunnerCallTimeoutError(str(event))
        await self.emit_to_runner(runner, event, data)

    async def call_runner(
        self, runner: Runner, event: str, data: dict[str, Any], *, ack_timeout: float
    ) -> dict[str, Any]:
        await self.emit_to_runner(runner, event, data)
        assert ack_timeout < 15
        if self.failure is not None:
            raise self.failure
        terminal = self.terminals.get(data["terminal_id"])
        if terminal is None or (terminal.workspace_id, terminal.owner) != (
            data["workspace_id"],
            data["owner"],
        ):
            return {"ok": False, "code": "unknown", "error": "gone"}
        position = data["position"]
        terminal.sent = min(terminal.sent, 0 if position is None else position)
        return {"ok": True, "position": terminal.sent}

    def start_of(self, task: Task) -> dict[str, Any] | None:
        """Return the request for the terminal of a task, if it arrived."""
        starts = self.events("task:start_terminal")
        return next((s for s in starts if s["task_id"] == str(task.pk)), None)

    def events(self, *names: str) -> list[dict[str, Any]]:
        """Return what arrived of these events."""
        return [data for event, data in self.received if event in names]


class ApiProcess:
    """One API process: its Socket.IO server and services, nothing before them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, runner: TerminalRunner) -> None:
        monkeypatch.setattr(realtime, "_frontend_subscriptions", defaultdict(set))
        monkeypatch.setattr(realtime, "_frontend_sid_workspaces", defaultdict(set))
        monkeypatch.setattr(realtime, "_frontend_users", {})
        self.runner = runner
        self.events = SharedEvents()
        self.server = self.events.server()
        self._clients: list[SocketIoClient] = []
        monkeypatch.setattr(realtime._server, "server", self.server)
        frontend_socket.register_frontend_handlers(self.server)
        self.service = RunnerService(sio_server=self.server)
        transport: Any = self.service.runner_transport
        transport.emit_to_runner = runner.emit_to_runner
        transport.call_runner = runner.call_runner
        transport.deliver = runner.deliver
        monkeypatch.setattr(
            "apps.runners.services.composition._root.service", self.service
        )
        self.terminals = self.service.terminal_sessions

    async def client(self, user: User) -> SocketIoClient:
        """Sign *user* in and connect the client."""
        tokens = await sync_to_async(DjangoJWTBackend().generate_tokens)(user)
        auth = {"token": tokens.access_token}
        client = SocketIoClient(self.server, "/frontend", auth)
        await client.start()
        # Its connection ends with the object otherwise.
        self._clients.append(client)
        return client

    async def start(
        self,
        workspace: Workspace,
        user: User,
        client_id: str | None = None,
        *,
        terminal_id: str | None = None,
    ) -> str:
        """Start a terminal over REST and let the runner open it."""
        task = await self.terminals.start_terminal(
            workspace.id, user_id=user.pk, client_id=client_id
        )
        return await self.opened(task, terminal_id)

    async def opened(self, task: Task, terminal_id: str | None = None) -> str:
        """Let the runner open the terminal of *task*."""
        await poll_until(lambda: self.runner.start_of(task) is not None)
        request = self.runner.start_of(task)
        assert request is not None
        opened = terminal_id or f"terminal-{uuid.uuid4().hex[:8]}"
        self.runner.terminals[opened] = _Terminal(
            request["workspace_id"], request.get("owner")
        )
        started: runner_events.TerminalStarted = {
            "task_id": request["task_id"],
            "workspace_id": request["workspace_id"],
            "terminal_id": opened,
        }
        if self.runner.resumes:
            started["position"] = 0
        await self.terminals.handle_terminal_started(self.runner.id, started)
        return opened

    async def prints(self, terminal_id: str, text: bytes = b"") -> None:
        """Let a terminal print and the runner send what it has not sent yet."""
        terminal = self.runner.terminals[terminal_id]
        terminal.output += text
        data: runner_events.TerminalOutput = {
            "workspace_id": terminal.workspace_id,
            "terminal_id": terminal_id,
            "data": base64.b64encode(terminal.output[terminal.sent :]).decode(),
        }
        if self.runner.resumes:
            data["position"] = terminal.sent
        terminal.sent = len(terminal.output)
        await self.terminals.handle_terminal_output(self.runner.id, data)


def output(event: list[Any]) -> tuple[int | None, bytes]:
    """Return position and bytes of an output event."""
    name, data = event
    assert name == "terminal:output", event
    return data.get("position"), base64.b64decode(data["data"])


@sync_to_async
def set_runner(runner: Runner, **fields: object) -> None:
    """Change the row of a runner."""
    Runner.objects.filter(pk=runner.pk).update(**fields)


async def connect_runner(runner: Runner, *capabilities: str) -> None:
    """Connect a runner that registered with *capabilities*."""
    now = timezone.now()
    await set_runner(
        runner,
        status=RunnerStatus.ONLINE,
        sid="runner-sid",
        process_epoch="process-1",
        capabilities=list(capabilities),
        connected_at=now,
        last_heartbeat_at=now,
        disconnected_at=None,
    )


async def disconnect_runner(runner: Runner) -> None:
    """Lose the connection of a runner."""
    await set_runner(
        runner, status=RunnerStatus.OFFLINE, sid="", disconnected_at=timezone.now()
    )


def address(workspace: Workspace, terminal_id: str) -> dict[str, Any]:
    return {"workspace_id": str(workspace.id), "terminal_id": terminal_id}


async def watch(client: SocketIoClient, workspace: Workspace) -> None:
    """Let a client watch the workspace, as the clients do for its events."""
    await client.emit(
        "frontend:subscribe_workspace", {"workspace_id": str(workspace.id)}
    )
    await poll_until(
        lambda: client.sid in realtime._frontend_subscriptions[str(workspace.id)]
    )


async def receives(machine: TerminalRunner, *names: str, count: int = 1) -> list[Any]:
    """Wait until the runner received *count* of these events."""
    await poll_until(lambda: len(machine.events(*names)) >= count)
    return machine.events(*names)
