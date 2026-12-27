"""Runners of an earlier release with this backend, and this runner in their place.

``scripts/release/mixed_versions.py`` unpacks the release and names it in
``OLDER_RELEASE``. Its execution worker is part of the tests that start several of
them (``process_fixtures``). The guest of the runner is this host.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import tempfile
import uuid
from asyncio.subprocess import PIPE, Process
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from pathlib import Path

import pytest
from asgiref.sync import sync_to_async

from apps.runners.models.runners import Runner
from tests.apps.harness.execution.process_fixtures import (
    OLDER_RELEASE,
    process_environment,
)
from tests.apps.harness.support.helpers import poll_until
from tests.support.api_server import (
    BACKEND_ROOT,
    RUNNER_TOKEN,
    ApiServer,
    Peer,
    World,
    build_world,
    open_browser,
)
from tests.support.redis_server import RedisServer
from tests.support.screen import Screen, start_terminal

pytestmark = pytest.mark.skipif(
    OLDER_RELEASE is None, reason="needs OLDER_RELEASE (scripts/release)"
)

EARLIER = OLDER_RELEASE or Path()
CURRENT = BACKEND_ROOT.parent
#: Starting the runner or a backend process takes seconds, a reconnection too.
PATIENCE = 60.0


class Host:
    """The host of the runner: its state, its guest and one runner at a time."""

    def __init__(self, directory: Path, world: World, port: int) -> None:
        self._directory = directory
        self._guest = directory / "g"
        #: Where an agent has to have its configuration.
        self.agent = self._guest / "agents" / str(uuid.uuid4()) / "config"
        self.agent.mkdir(parents=True)
        self._environment = {
            **os.environ,
            "TEST_GUEST": str(world.workspace.id),
            "TEST_GUEST_ROOT": str(self._guest),
            "RUNNER_STATE_DIR": str(directory / "state"),
            "RUNNER_API_TOKEN": RUNNER_TOKEN,
            "RUNNER_BACKEND_URL": f"http://127.0.0.1:{port}",
        }
        self._runner_id = world.workspace.runner_id
        self._process: Process | None = None
        self.logs: list[Path] = []

    async def _epoch(self) -> str:
        """Return the identity of the runner process that is connected."""
        runner = await Runner.objects.aget(id=self._runner_id)
        return runner.process_epoch if runner.is_online else ""

    async def start(self, release: Path) -> None:
        """Start the runner of *release* and wait until the backend knows it."""
        runner = await Runner.objects.aget(id=self._runner_id)
        log = self._directory / f"{len(self.logs)}.log"
        self.logs.append(log)
        project = release / "runner"
        with log.open("wb") as output:
            self._process = await asyncio.create_subprocess_exec(
                str(project / ".venv" / "bin" / "python"),
                *("-m", "tests.support.guest_runner"),
                env=self._environment,
                cwd=project,
                stdout=output,
                stderr=output,
            )

        async def is_known() -> bool:
            return await self._epoch() not in {"", runner.process_epoch}

        try:
            await poll_until(is_known, within=PATIENCE, interval=0.05)
        except TimeoutError:
            raise AssertionError(log.read_text()[-4000:]) from None

    async def stop(self, number: signal.Signals) -> None:
        """End the runner; what its guest does goes on."""
        if self._process is not None and self._process.returncode is None:
            self._process.send_signal(number)
            await asyncio.wait_for(self._process.wait(), 90)

    async def close(self) -> None:
        """End the runner and what a failed test left running in the guest."""
        await self.stop(signal.SIGKILL)
        for identity in self._guest.glob("processes/*/identity"):
            ending = await asyncio.create_subprocess_exec(
                sys.executable,
                *("-m", "src.runtime.guest_launcher", str(identity.parent), "close"),
                cwd=CURRENT / "runner",
            )
            assert await ending.wait() == 0


class Agent:
    """An agent in the guest, held by a process of the backend as by its worker."""

    def __init__(self, process: Process, log: Path) -> None:
        self._process = process
        self._log = log

    @property
    def _input(self) -> asyncio.StreamWriter:
        assert self._process.stdin is not None
        return self._process.stdin

    def type(self, text: bytes) -> None:
        """Send it a line."""
        self._input.write(text)

    async def answers(self, text: bytes) -> None:
        """Wait until it wrote *text*, and nothing else since the last time."""
        assert self._process.stdout is not None
        try:
            async with asyncio.timeout(PATIENCE):
                answer = await self._process.stdout.readexactly(len(text))
        except (TimeoutError, asyncio.IncompleteReadError):
            raise AssertionError(self._log.read_text()[-4000:]) from None
        assert answer == text

    async def end(self) -> int:
        """Close its input, so that it ends; return the exit code."""
        self._input.close()
        async with asyncio.timeout(PATIENCE):
            return await self._process.wait()

    async def close(self) -> None:
        """Do not outlive the test."""
        if self._process.returncode is None:
            self._process.kill()
            await self._process.wait()


class Installation:
    """This backend with a runner on a host of its own."""

    def __init__(self, directory: Path, state: Path, world: World) -> None:
        self.world = world
        self._state = state
        self._redis = RedisServer()
        self.api = ApiServer(state, self._redis.url)
        self.host = Host(directory, world, self.api.port)
        self._agents: list[Agent] = []

    async def start(self) -> None:
        """Start the backend."""
        await self._redis.start()
        await self.api.start()

    async def start_agent(self) -> Agent:
        """Start an agent in the guest."""
        log = self._state / "agent.log"
        environment = process_environment(self._state)
        with log.open("wb") as errors:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                *("-m", "tests.support.agent_process"),
                *(str(self.world.workspace.id), str(self.host.agent)),
                env={**environment, "REDIS_URL": self._redis.url},
                cwd=BACKEND_ROOT,
                stdin=PIPE,
                stdout=PIPE,
                stderr=errors,
            )
        self._agents.append(Agent(process, log))
        return self._agents[-1]

    async def close(self) -> None:
        """End everything a test started."""
        for agent in self._agents:
            await agent.close()
        await self.host.close()
        await self.api.stop()
        await self._redis.stop()


@pytest.fixture
async def installation(
    transactional_db: None, tmp_path: Path
) -> AsyncIterator[Installation]:
    world = await sync_to_async(build_world)()
    # The guest's sockets need a short path.
    with tempfile.TemporaryDirectory(prefix="oc-") as directory:
        installation = Installation(Path(directory), tmp_path, world)
        try:
            await installation.start()
            yield installation
        finally:
            await installation.close()


async def _open_terminal(installation: Installation, browser: Peer) -> Screen:
    """Open a terminal of the guest in the browser."""
    await start_terminal(installation.api, installation.world)
    await poll_until(lambda: browser.events("terminal:started"), within=PATIENCE)
    started = browser.events("terminal:started")[0]
    names = {name: started[name] for name in ("workspace_id", "terminal_id")}
    screen = Screen(names)
    await screen.attach(browser)
    return screen


async def test_work_goes_on_through_an_update_of_the_runner_and_the_way_back(
    installation: Installation,
) -> None:
    """The next runner reads the state of the earlier one, and the other way round."""
    host = installation.host
    async with AsyncExitStack() as sockets:
        browser = await open_browser(
            sockets, installation.api, installation.world.token
        )
        await host.start(EARLIER)
        screen = await _open_terminal(installation, browser)
        agent = await installation.start_agent()
        shown = b"ready\n"
        await agent.answers(shown)

        steps = [
            (EARLIER, signal.SIGTERM),
            (CURRENT, signal.SIGTERM),
            (EARLIER, signal.SIGKILL),
            (CURRENT, signal.SIGKILL),
            (EARLIER, signal.SIGTERM),
        ]
        for number, (_, end) in enumerate(steps, start=1):
            await screen.type(b"%d\n" % number)
            agent.type(b"%d\n" % number)
            shown += b"%d %d\n" % (number, number)
            await screen.shows(shown, within=PATIENCE)
            await agent.answers(b"%d %d\n" % (number, number))
            if number == len(steps):
                break
            await host.stop(end)
            await host.start(steps[number][0])

        assert await agent.end() == 0
        await screen.type(b"\x04")
        await poll_until(lambda: browser.events("terminal:closed"), within=PATIENCE)
        assert browser.events("terminal:closed")[0]["reason"] == "exited"


async def test_an_earlier_runner_goes_on_with_a_restarted_api(
    installation: Installation,
) -> None:
    api, host = installation.api, installation.host
    async with AsyncExitStack() as sockets:
        browser = await open_browser(sockets, api, installation.world.token)
        await host.start(EARLIER)
        screen = await _open_terminal(installation, browser)
        agent = await installation.start_agent()
        await agent.answers(b"ready\n")
        await screen.shows(b"ready\n", within=PATIENCE)

        await api.stop()
        agent.type(b"while it is away\n")
        await api.start()
        returned = await open_browser(sockets, api, installation.world.token)
        await screen.attach(returned)
        await agent.answers(b"1 while it is away\n")
        await screen.type(b"back\n", within=PATIENCE)
        await screen.shows(b"ready\n1 back\n", within=PATIENCE)
        assert await agent.end() == 0
