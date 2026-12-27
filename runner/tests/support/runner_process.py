"""The runner as systemd starts it, on a host that a test decides about.

``TEST_HOST`` says how the host is: ``ready``, ``missing`` until the file
``host-is-there`` exists beside the runner's state, or ``hanging``.
``TEST_FAULT`` is a fault of the runner itself: ``work`` ends by itself, or the
``stop`` breaks or is ``endless``.
"""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path

from typing_extensions import override

from src import main
from src.application import RunnerApplication
from src.config import RunnerSettings
from src.runtime.base import RuntimeInventory, RuntimeWorkspaceInfo
from tests.support.runtime import FakeRuntime


class _Host(FakeRuntime):
    """A host without guests."""

    def __init__(self, settings: RunnerSettings) -> None:
        self._sign = Path(settings.state_dir).parent / "host-is-there"

    @override
    async def prepare_host(self) -> None:
        host = os.environ["TEST_HOST"]
        if host == "hanging":
            # As a call into a libvirt that does not answer: nothing ends it.
            await asyncio.to_thread(threading.Event().wait, 600)
        if host == "missing" and not await asyncio.to_thread(self._sign.exists):
            raise ConnectionRefusedError("libvirt")

    @override
    async def list_workspaces(self) -> list[RuntimeWorkspaceInfo]:
        return []

    @override
    async def inventory(self) -> RuntimeInventory:
        return RuntimeInventory(complete=True)


class _Runner(RunnerApplication):
    """The runner with the fault that a test asks for."""

    _fault = os.environ.get("TEST_FAULT")

    @override
    async def start(self) -> None:
        if self._fault == "work":
            raise RuntimeError("nobody expected this")
        await super().start()

    @override
    async def stop(self) -> None:
        if self._fault == "endless":
            await asyncio.to_thread(threading.Event().wait, 600)
        await super().stop()
        if self._fault == "stop":
            raise OSError("No space left on device")


if __name__ == "__main__":
    main.QemuRuntime = _Host
    main.RunnerApplication = _Runner
    main._STOP_TIMEOUT = float(os.environ.get("TEST_STOP_TIMEOUT", main._STOP_TIMEOUT))
    main.main()
