"""The process as systemd sees it: ready early, ended in order, never stuck."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

import pytest
import socketio
from aiohttp import web

from src.config import RunnerSettings
from tests.support.guest import short_directory
from tests.support.waiting import eventually

_PROJECT = Path(__file__).parent.parent


class _Unit:
    """A runner process and what systemd and the installer learn from it."""

    def __init__(self, directory: Path, port: int) -> None:
        self.state = directory / "state"
        self.port = port
        self.told: list[str] = []
        self._systemd = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self._systemd.bind(str(directory / "notify"))
        self._systemd.setblocking(False)
        self._environment = {
            **os.environ,
            "NOTIFY_SOCKET": str(directory / "notify"),
            "WATCHDOG_USEC": "2000000",
            "RUNNER_STATE_DIR": str(self.state),
            "RUNNER_API_TOKEN": "token",
            "RUNNER_BACKEND_URL": f"http://127.0.0.1:{port}",
            "PYTHONWARNINGS": "error",
        }
        self.processes: list[asyncio.subprocess.Process] = []

    async def start(
        self, host: str = "ready", **environment: str
    ) -> asyncio.subprocess.Process:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            *("-m", "tests.support.runner_process"),
            cwd=_PROJECT,
            env={**self._environment, "TEST_HOST": host, **environment},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        self.processes.append(process)
        return process

    def has_told(self, state: str) -> bool:
        with suppress(BlockingIOError):
            while True:
                self.told.append(self._systemd.recv(1000).decode())
        return state in self.told

    def forget(self) -> None:
        """Forget what earlier processes told, also what nobody has read yet."""
        self.has_told("")
        self.told.clear()

    def status(self) -> dict[str, Any]:
        """Return the status of the process that runs now."""
        try:
            status = json.loads((self.state / "control" / "status.json").read_text())
        except FileNotFoundError:
            return {}
        return status if status["pid"] == self.processes[-1].pid else {}

    async def close(self) -> None:
        for process in self.processes:
            if process.returncode is None:
                process.kill()
            await process.communicate()
        self._systemd.close()


@pytest.fixture
async def unit() -> AsyncIterator[_Unit]:
    with short_directory() as directory, socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
        reservation.close()
        unit = _Unit(Path(directory), port)
        yield unit
        await unit.close()


async def _end(process: asyncio.subprocess.Process, number: int, limit: float) -> str:
    """End the process with a signal and return its output."""
    process.send_signal(number)
    output, _ = await asyncio.wait_for(process.communicate(), limit)
    return output.decode()


async def test_a_runner_without_a_backend_is_ready_and_ends_in_order(
    unit: _Unit,
) -> None:
    process = await unit.start()
    await eventually(lambda: unit.has_told("READY=1"), timeout=30)
    # Not connected is a state that is told, not a reason to be started again.
    await eventually(lambda: "error" in unit.status(), timeout=10)
    await eventually(
        lambda: unit.status().get("error", "").startswith("Connection"), timeout=10
    )
    assert unit.status()["connected"] is False
    await eventually(lambda: unit.has_told("WATCHDOG=1"), timeout=10)

    output = await _end(process, signal.SIGTERM, 15)
    assert process.returncode == 0, output
    assert unit.has_told("STOPPING=1")
    assert unit.told.index("READY=1") < unit.told.index("STOPPING=1")
    assert "runner_stopped" in output
    assert "Traceback" not in output


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
async def test_a_host_that_hangs_keeps_the_runner_neither_from_being_ready_nor_from_ending(
    unit: _Unit, number: signal.Signals
) -> None:
    process = await unit.start("hanging")
    await eventually(lambda: unit.has_told("READY=1"), timeout=30)
    await eventually(lambda: "error" in unit.status(), timeout=10)
    assert unit.status()["error"] == "The host is being prepared"
    # The second signal, of an impatient person, changes nothing.
    process.send_signal(number)
    output = await _end(process, number, 15)
    assert process.returncode == 0, output
    assert "Traceback" not in output


async def test_a_runner_whose_work_ended_makes_room_for_the_next(unit: _Unit) -> None:
    process = await unit.start(TEST_FAULT="work")
    output, _ = await asyncio.wait_for(process.communicate(), 30)
    assert process.returncode == 1
    assert "runner_fatal_error" in output.decode()
    assert "nobody expected this" in output.decode()
    assert unit.has_told("STOPPING=1")

    await _next_one_works(unit)


@pytest.mark.parametrize(
    ("fault", "told"),
    [("endless", "runner_stop_timed_out"), ("stop", "runner_stop_failed")],
)
async def test_a_stop_that_does_not_succeed_ends_the_process_all_the_same(
    unit: _Unit, fault: str, told: str
) -> None:
    process = await unit.start(TEST_FAULT=fault, TEST_STOP_TIMEOUT="2")
    await eventually(lambda: "error" in unit.status(), timeout=30)
    output = await _end(process, signal.SIGTERM, 15)
    assert process.returncode == 0, output
    assert told in output

    await _next_one_works(unit)


async def _next_one_works(unit: _Unit) -> None:
    """Check that systemd's next process gets the state the last one left."""
    unit.forget()
    process = await unit.start()
    await eventually(lambda: unit.has_told("READY=1"), timeout=30)
    output = await _end(process, signal.SIGTERM, 15)
    assert process.returncode == 0, output


async def test_a_second_runner_on_the_same_state_ends_before_it_is_ready(
    unit: _Unit,
) -> None:
    first = await unit.start("hanging")
    await eventually(lambda: unit.has_told("READY=1"), timeout=30)
    unit.forget()
    second = await unit.start()
    output, _ = await asyncio.wait_for(second.communicate(), 30)
    assert second.returncode == 1
    assert "runner_fatal_error" in output.decode()
    assert not unit.has_told("READY=1")
    assert first.returncode is None


@asynccontextmanager
async def _backend(
    port: int, is_welcome: Callable[[], bool]
) -> AsyncGenerator[asyncio.Queue[dict[str, Any]]]:
    """Serve as the backend; yield the registrations of runners."""
    registered: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    server = socketio.AsyncServer(async_mode="aiohttp")

    @server.on("connect")
    async def connect(_sid: str, _environ: object, auth: dict[str, Any]) -> bool:
        assert auth == {"token": "token"}
        return is_welcome()

    @server.on("runner:register")
    async def register(_sid: str, data: dict[str, Any]) -> None:
        await registered.put(data)

    application = web.Application()
    server.attach(application, socketio_path=RunnerSettings().socketio_path)
    runner = web.AppRunner(application, shutdown_timeout=1)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    try:
        yield registered
    finally:
        await server.shutdown()
        await runner.cleanup()


async def test_the_status_follows_the_host_and_the_connection(unit: _Unit) -> None:
    welcome = asyncio.Event()
    async with _backend(unit.port, welcome.is_set) as registered:
        process = await unit.start("missing")
        await eventually(
            lambda: (
                unit.status().get("error")
                == "The host is not ready: ConnectionRefusedError"
            ),
            timeout=30,
        )
        (unit.state.parent / "host-is-there").touch()
        # The person who updates reads this in the terminal.
        await eventually(
            lambda: unit.status().get("error") == "Connection rejected by server",
            timeout=15,
        )
        welcome.set()
        registration = await asyncio.wait_for(registered.get(), 15)
        await eventually(lambda: unit.status()["connected"] is True, timeout=5)
        assert "error" not in unit.status()
        assert unit.status()["version"] == registration["version"]

        output = await _end(process, signal.SIGTERM, 15)
        assert process.returncode == 0, output
