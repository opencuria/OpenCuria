"""The API server as its image starts it, and clients on real connections."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import socket
import sys
from asyncio.subprocess import Process
from collections.abc import Callable, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import websockets

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.runners.models.workspaces import Workspace
from common.tickets import DESKTOP_TICKETS
from common.utils import hash_token
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.accounts.factories import login_grant
from tests.apps.harness.execution.process_fixtures import process_environment
from tests.apps.harness.support.helpers import create_session, poll_until
from tests.apps.runners.factories import (
    api_headers,
    create_member,
    create_org,
    create_runner,
    create_workspace,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]
RUNNER_TOKEN = "runner-token"
#: Socket.IO path of every client; the web server in front rewrites the others.
WIRE = "/ws/runner/?EIO=4&transport="


@dataclass(frozen=True)
class World:
    """What the clients of the server belong to."""

    workspace: Workspace
    token: str
    desktop_cookie: str
    api_key: dict[str, str]
    chat_id: str


def build_world() -> World:
    org = create_org()
    user = create_member(org)
    runner = create_runner(org)
    runner.api_token_hash = hash_token(RUNNER_TOKEN)
    runner.save()
    workspace = create_workspace(
        runner=runner, created_by=user, status=WorkspaceStatus.RUNNING
    )
    chat = create_session(workspace, created_by=user)
    assert HarnessSessionRepository.reserve_run(chat.id)
    return World(
        workspace=workspace,
        token=DjangoJWTBackend().generate_tokens(user).access_token,
        desktop_cookie=DESKTOP_TICKETS.issue_cookie(
            str(workspace.id), login_grant(user)
        ),
        api_key=api_headers(user, org, ["mcp"]),
        chat_id=str(chat.id),
    )


class ApiServer:
    """The API server as the image starts it, on a port of its own."""

    def __init__(self, state: Path, redis_url: str) -> None:
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            self.port = int(reservation.getsockname()[1])
        self.log = state / "api.log"
        self._script = state / "entrypoint.sh"
        self._script.write_text(
            (BACKEND_ROOT / "entrypoint.sh")
            .read_text(encoding="utf-8")
            .replace("--port 8000", f"--port {self.port}")
            .replace("--host 0.0.0.0", "--host 127.0.0.1"),
            encoding="utf-8",
        )
        programs = Path(sys.executable).parent
        self._environment = {
            **process_environment(state),
            "REDIS_URL": redis_url,
            "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}",
        }
        self._process: Process | None = None

    @property
    def process(self) -> Process:
        """The server's process; the script became it."""
        assert self._process is not None
        return self._process

    @property
    def http(self) -> httpx.AsyncClient:
        """A client of the REST API."""
        return httpx.AsyncClient(base_url=f"http://127.0.0.1:{self.port}", timeout=60)

    def websocket(self, path: str, **headers: str) -> websockets.connect:
        """A WebSocket to *path*."""
        return websockets.connect(
            f"ws://127.0.0.1:{self.port}{path}", additional_headers=headers
        )

    async def start(self) -> None:
        """Start and wait until it answers."""
        with self.log.open("wb") as output:
            self._process = await asyncio.create_subprocess_exec(
                "bash",
                str(self._script),
                env=self._environment,
                cwd=BACKEND_ROOT,
                stdout=output,
                stderr=output,
            )

        async def answers() -> bool:
            assert self.process.returncode is None, self.log.read_text()[-4000:]
            try:
                async with self.http as http:
                    return (await http.get("/api/v1/version/")).is_success
            except httpx.TransportError:
                return False

        await poll_until(answers, within=40, interval=0.1)

    async def stop(self) -> None:
        """Do not outlive the test."""
        if self.process.returncode is None:
            self.process.kill()
            await self.process.wait()


@dataclass
class Peer:
    """A Socket.IO client on a WebSocket: everything it hears, and how it ended."""

    socket: websockets.ClientConnection
    #: What it answers an event that asks for an answer.
    answer: Callable[[str, Any], object] = lambda _event, _data: None

    def __post_init__(self) -> None:
        self.heard: list[Any] = []
        self.listening = asyncio.create_task(self._listen())

    async def _listen(self) -> int:
        """Listen until the connection ends; return the close code."""
        with contextlib.suppress(websockets.ConnectionClosed):
            while True:
                await self._take(str(await self.socket.recv()))
        return self.socket.close_code or 0

    async def _take(self, text: str) -> None:
        if text == "2":
            await self.socket.send("3")
        call = re.match(r"42(?:/frontend,)?(\d*)(\[.*)", text, re.DOTALL)
        if call is None:
            self.heard.append(text)
            return
        event = json.loads(call[2])
        self.heard.append(event)
        if call[1]:
            await self.socket.send(f"43{call[1]}{json.dumps([self.answer(*event)])}")

    async def say(self, event: str, data: object, *, namespace: str = "") -> None:
        """Send an event."""
        await self.socket.send(f"42{namespace}{json.dumps([event, data])}")

    def events(self, name: str) -> list[Any]:
        """Return the data of every event *name* so far."""
        return [heard[1] for heard in self.heard if heard[0] == name]

    async def hears(self, start: str) -> None:
        """Wait for a packet that starts with *start*."""
        await poll_until(
            lambda: any(str(text).startswith(start) for text in self.heard)
        )


async def open_browser(sockets: AsyncExitStack, api: ApiServer, token: str) -> Peer:
    """Connect a client of the user of *token*."""
    wire = await sockets.enter_async_context(api.websocket(f"{WIRE}websocket"))
    browser = Peer(wire)
    await wire.send(f"40/frontend,{json.dumps({'token': token})}")
    await browser.hears("40/frontend,")
    return browser


async def open_runner(
    sockets: AsyncExitStack,
    api: ApiServer,
    world: World,
    *,
    answer: Callable[[str, Any], object] = lambda _event, _data: {"ok": True},
    capabilities: Sequence[str] = (),
) -> Peer:
    """Connect the runner; it reports the desktop of the workspace."""
    wire = await sockets.enter_async_context(
        api.websocket(f"{WIRE}websocket", Authorization=f"Bearer {RUNNER_TOKEN}")
    )
    runner = Peer(wire, answer=answer)
    await wire.send("40")
    await runner.hears("40")
    register = {
        "status": "ready",
        "inventory_epoch": "inventory-1",
        "desktop_leases": {"epoch": "epoch-1"},
        "capabilities": list(capabilities),
    }
    desktop = {
        "port": 6901,
        "guest_ip": "10.0.0.2",
        "viewer": True,
        "computer_use": False,
        "mcp": False,
        "holder_count": 1,
        "generation": 1,
        "epoch": "epoch-1",
    }
    heartbeat = {
        "workspaces": [
            {
                "workspace_id": str(world.workspace.id),
                "status": "running",
                "desktop_epoch": "epoch-1",
                "desktop_generation": 1,
                "desktop": desktop,
            }
        ],
        "workspace_states_observed": True,
        "snapshot_complete": True,
        "desktop_epoch": "epoch-1",
    }
    await runner.say("runner:register", register)
    await runner.say("runner:heartbeat", heartbeat)
    return runner
