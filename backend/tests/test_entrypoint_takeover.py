"""A terminal goes on in the next API server, which runs beside the ending one."""

from __future__ import annotations

import asyncio
import base64
import signal
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from asgiref.sync import sync_to_async

from apps.accounts.auth_backends import DjangoJWTBackend
from tests.apps.harness.support.helpers import poll_until
from tests.apps.runners.factories import create_member
from tests.support.api_server import (
    ApiServer,
    Peer,
    World,
    build_world,
    open_browser,
    open_runner,
)
from tests.support.redis_server import RedisServer, redis_available
from tests.support.screen import Screen, start_terminal

CAPABILITIES = ("requests.replay", "streams.resume", "terminals.attach")


@dataclass
class Terminal:
    """The one terminal of a runner; it outlives the runner's connections."""

    workspace_id: str
    owner: str = ""
    output: bytes = b""
    connection: Peer | None = None
    sending: set[asyncio.Task[None]] = field(default_factory=set[asyncio.Task[None]])

    @property
    def names(self) -> dict[str, str]:
        return {"workspace_id": self.workspace_id, "terminal_id": "terminal-1"}

    async def connect(
        self, sockets: AsyncExitStack, api: ApiServer, world: World
    ) -> None:
        self.connection = await open_runner(
            sockets, api, world, answer=self.answer, capabilities=CAPABILITIES
        )

    async def open(self) -> None:
        """Open it as soon as the backend asks for a terminal."""
        assert self.connection is not None
        asked = self.connection
        await poll_until(lambda: asked.events("task:start_terminal"), within=10)
        request = asked.events("task:start_terminal")[0]
        self.owner = request["owner"]
        started = {**self.names, "task_id": request["task_id"], "position": 0}
        await asked.say("terminal:started", started)

    async def write(self, text: bytes) -> None:
        """Produce output; it reaches the backend while there is a connection."""
        position = len(self.output)
        self.output += text
        await self._send(position)

    async def _send(self, position: int) -> None:
        assert self.connection is not None
        if self.connection.listening.done() or position == len(self.output):
            return
        data = base64.b64encode(self.output[position:]).decode()
        output = {**self.names, "data": data, "position": position}
        await self.connection.say("terminal:output", output)

    def answer(self, event: str, data: Any) -> object:
        if event != "terminal:attach":
            return {"ok": True}
        if (data["owner"], data["terminal_id"]) != (self.owner, "terminal-1"):
            return {"ok": False, "code": "unknown", "error": "gone"}
        position = min(data["position"] or 0, len(self.output))
        sending = asyncio.create_task(self._send(position))
        self.sending.add(sending)
        sending.add_done_callback(self.sending.discard)
        return {"ok": True, "position": position}


@pytest.fixture
async def world(transactional_db: None) -> World:
    return await sync_to_async(build_world)()


@pytest.fixture
async def servers(world: World, tmp_path: Path) -> AsyncIterator[list[ApiServer]]:
    """Two API servers of one installation; only the first runs yet."""
    if not redis_available():
        pytest.skip("redis-server is required for the API server")
    redis = RedisServer()
    states = [tmp_path / "first", tmp_path / "second"]
    for state in states:
        state.mkdir()
    both = [ApiServer(state, redis.url) for state in states]
    await redis.start()
    try:
        await both[0].start()
        yield both
    finally:
        for server in both:
            await server.stop()
        await redis.stop()


def _stranger_token(world: World) -> str:
    organization = world.workspace.runner.organization
    assert organization is not None
    stranger = create_member(organization)
    return DjangoJWTBackend().generate_tokens(stranger).access_token


async def test_a_terminal_goes_on_in_the_next_api_server(
    servers: list[ApiServer], world: World
) -> None:
    first, second = servers
    terminal = Terminal(str(world.workspace.id))
    screen, other_screen = Screen(terminal.names), Screen(terminal.names)
    async with AsyncExitStack() as sockets:
        browser = await open_browser(sockets, first, world.token)
        await terminal.connect(sockets, first, world)
        await start_terminal(first, world)
        await terminal.open()
        await poll_until(lambda: browser.events("terminal:started"), within=10)
        await screen.attach(browser)
        await terminal.write(b"$ make\n")
        await screen.shows(b"$ make\n")

        # The next version runs beside this one; clients of both see the terminal,
        # whose runner is still connected to the first.
        await second.start()
        tab = await open_browser(sockets, second, world.token)
        await other_screen.attach(tab)
        await other_screen.shows(b"$ make\n")
        assert tab.events("terminal:attached") == [{**terminal.names, "position": 0}]

        # The first ends. Its clients go to the second one by one, and the terminal
        # works on while neither its runner nor its user is connected.
        first.process.send_signal(signal.SIGTERM)
        assert await asyncio.wait_for(browser.listening, 5) == 1012
        assert terminal.connection is not None
        assert await asyncio.wait_for(terminal.connection.listening, 5) == 1012
        assert await asyncio.wait_for(first.process.wait(), 10) == -signal.SIGTERM
        await terminal.write(b"cc main.c\n")
        returned = await open_browser(sockets, second, world.token)
        await screen.attach(returned)
        await terminal.connect(sockets, second, world)
        await terminal.write(b"done\n")
        await screen.shows(b"$ make\ncc main.c\ndone\n")
        await screen.type(b"exit\n")
        runner = terminal.connection
        await poll_until(lambda: runner.events("terminal:input"), within=10)
        typed = {**terminal.names, "data": base64.b64encode(b"exit\n").decode()}
        assert runner.events("terminal:input") == [typed]

        # Somebody else never gets it.
        token = await sync_to_async(_stranger_token)(world)
        stranger = await open_browser(sockets, second, token)
        await Screen(terminal.names).attach(stranger)
        await poll_until(lambda: stranger.events("terminal:closed"), within=10)
        assert stranger.events("terminal:closed")[0]["reason"] == "unknown"
        assert not stranger.events("terminal:output")
    assert "Traceback" not in second.log.read_text()
