"""Tests for a run that starts while its runner is away for an update."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from uuid import uuid4

import pytest
from typing_extensions import override

from apps.harness.access.base import RunnerAccessorError, WorkspaceByteStream
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.mcp_client.runtime import McpRuntime
from apps.runners.exceptions import RunnerOfflineError
from tests.apps.harness.computer_use.lease_fixtures import (
    FakeDesktopRunner,
    LedgerAccessor,
)
from tests.apps.harness.mcp_client.mcp_fixtures import (
    ScriptedAccessor,
    prepared_servers,
)
from tests.apps.harness.support.resuming_runner import fast_reconnects
from tests.support.runner_links import RunnerRow

#: What a request waits by default, far less than the runner is away here.
DEFAULT_SECONDS = 0.05


@dataclass
class PresentOrAway(FakeDesktopRunner):
    """Gets a request only while it is connected."""

    row: RunnerRow = field(default_factory=RunnerRow)

    @property
    def away(self) -> bool:
        return not self.row.row.sid

    @override
    async def emit(self, event: str, payload: object) -> None:
        if self.away:
            raise RunnerOfflineError(str(self.row.row.id))
        await super().emit(event, payload)


class Start:
    """The start of a run whose accessor reaches its runner over a real link."""

    def __init__(self, *servers: str) -> None:
        self.runner = PresentOrAway(str(uuid4()))
        self.row = self.runner.row
        self.accessor = LedgerAccessor(
            self.runner,
            link=self.row.links.link(self.row.read()),
            default_timeout=DEFAULT_SECONDS,
        )
        self.accessor.opener = self._open
        self.runtime = McpRuntime()
        self._servers = servers
        self._processes = ScriptedAccessor(dict.fromkeys(servers))

    async def _open(self, launch: ProcessStreamLaunch) -> WorkspaceByteStream:
        if self.runner.away:
            raise TimeoutError("the runner is away")
        return await self._processes.open_process(launch)

    async def run(self) -> None:
        """Do what every engine does before its process starts."""
        await self.runtime.setup(prepared_servers(*self._servers), self.accessor)
        await self.runtime.execution_accessor(self.accessor)


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch, settings) -> None:
    fast_reconnects(monkeypatch)
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 300


@pytest.fixture
async def start(request: pytest.FixtureRequest) -> AsyncIterator[Start]:
    start = Start(*request.param)
    start.row.disconnect()
    yield start
    start.row.connect()
    await start.runtime.aclose()


@pytest.mark.parametrize("start", [("first",), ()], indirect=True)
async def test_a_start_waits_for_the_runner_and_misses_no_server(start: Start) -> None:
    starting = asyncio.create_task(start.run())
    await asyncio.sleep(4 * DEFAULT_SECONDS)
    assert not starting.done()

    start.row.connect("process-2")
    await asyncio.wait_for(starting, 2)

    assert start.runtime.skipped == []
    opened = tuple(conn.server_slug for conn in start.runtime.connections)
    assert opened == start._servers


@pytest.mark.parametrize("start", [("first",), ()], indirect=True)
async def test_a_stop_ends_a_waiting_start_at_once(start: Start) -> None:
    starting = asyncio.create_task(start.run())
    await asyncio.sleep(2 * DEFAULT_SECONDS)
    loop = asyncio.get_running_loop()
    stopped_at = loop.time()
    starting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await starting

    assert loop.time() - stopped_at < 0.2
    assert start.runtime.connections == []
    assert start.runner.requests == []


@pytest.mark.parametrize("start", [("first",), ()], indirect=True)
async def test_a_start_ends_with_a_runner_that_is_gone(start: Start, settings) -> None:
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 0.1
    with pytest.raises(RunnerAccessorError, match="offline"):
        await asyncio.wait_for(start.run(), 2)
