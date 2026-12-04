"""Progress of the unattended Windows installation."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from src.runtime.qemu.windows_install import _InstallProgress


@pytest.mark.asyncio
async def test_progress_relays_each_setup_line_once(tmp_path: Path) -> None:
    serial = tmp_path / "serial.log"
    sent: list[str] = []

    async def callback(line: str) -> None:
        sent.append(line)

    started = asyncio.get_running_loop().time()
    progress = _InstallProgress(serial, callback, started=started)
    await progress.report()
    serial.write_bytes(b"boot noise\r\nopencuria-setup: installing MSYS2\r\n")
    await progress.report()
    serial.write_bytes(
        b"opencuria-setup: installing MSYS2\r\nopencuria-setup: done\r\n"
    )
    await progress.report()

    assert sent == ["installing MSYS2", "done"]


@pytest.mark.asyncio
async def test_progress_sends_a_heartbeat_every_interval(tmp_path: Path) -> None:
    sent: list[str] = []

    async def callback(line: str) -> None:
        sent.append(line)

    started = asyncio.get_running_loop().time() - 600
    progress = _InstallProgress(tmp_path / "serial.log", callback, started=started)
    await progress.report()
    await progress.report()

    assert sent == [
        "Windows installation running (10 min)",
        "Windows installation running (10 min)",
    ]
    assert progress.next_heartbeat == started + 900
