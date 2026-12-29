"""Messages to systemd arrive, and their loss is no failure of the runner."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest
import structlog.testing

from src.services.systemd import feed_watchdog, notify
from tests.support.guest import short_directory


@pytest.fixture(params=["file", "abstract"])
def listener(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[socket.socket]:
    """Listen as systemd does, on a file or in the abstract namespace."""
    with (
        short_directory() as directory,
        socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as server,
    ):
        address = str(Path(directory) / "notify")
        if request.param == "abstract":
            address = "@" + address
        server.bind(address.replace("@", "\0", 1))
        server.settimeout(5)
        monkeypatch.setenv("NOTIFY_SOCKET", address)
        yield server


def test_systemd_hears_every_state(listener: socket.socket) -> None:
    notify("READY=1")
    notify("STOPPING=1")
    assert [listener.recv(100) for _ in range(2)] == [b"READY=1", b"STOPPING=1"]


async def test_the_watchdog_is_fed_well_within_its_limit(
    listener: socket.socket, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WATCHDOG_USEC", "200000")
    feeding = asyncio.create_task(feed_watchdog())
    await asyncio.sleep(0.5)
    feeding.cancel()
    listener.setblocking(False)
    heard = 0
    while True:
        try:
            assert listener.recv(100) == b"WATCHDOG=1"
        except BlockingIOError:
            break
        heard += 1
    assert heard >= 3


async def test_without_a_watchdog_there_is_nothing_to_feed(
    listener: socket.socket, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WATCHDOG_USEC", raising=False)
    await asyncio.wait_for(feed_watchdog(), 5)
    listener.setblocking(False)
    with pytest.raises(BlockingIOError):
        listener.recv(100)


def test_a_runner_started_by_hand_tells_nobody(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    with structlog.testing.capture_logs() as logs:
        notify("READY=1")
    assert logs == []


def test_a_systemd_that_does_not_listen_is_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOTIFY_SOCKET", str(tmp_path / "missing"))
    with structlog.testing.capture_logs() as logs:
        notify("READY=1")
    assert [entry["event"] for entry in logs] == ["systemd_not_notified"]
