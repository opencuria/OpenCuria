"""A runtime double with terminals that show what a test lets them show."""

from __future__ import annotations

import asyncio
import contextlib

from typing_extensions import override

from src.runtime.base import PtyHandle, PtyLaunch
from src.runtime.managed_process import ProcessOutput
from tests.support.runtime import FakeRuntime


class PtyRuntime(FakeRuntime):
    """Fake terminals whose output goes on until they end."""

    def __init__(self) -> None:
        self.events: list[tuple[str, PtyHandle]] = []
        self.launches: list[PtyLaunch] = []
        self.output: asyncio.Queue[bytes] = asyncio.Queue()
        self.written: list[bytes] = []
        self.resized: list[tuple[int, int]] = []
        self._position = 0
        self._over: list[PtyHandle] = []

    def end(self, handle: PtyHandle) -> None:
        """Let the terminal's program exit."""
        self._over.append(handle)

    @override
    async def workspace_exists(self, instance_id: str) -> bool:
        return True

    @override
    async def exec_pty(self, instance_id: str, launch: PtyLaunch) -> PtyHandle:
        handle = PtyHandle(instance_id, object())
        self.launches.append(launch)
        self.events.append(("open", handle))
        return handle

    @override
    async def pty_output(self, handle: PtyHandle, size: int = 4096) -> ProcessOutput:
        data = b""
        while not data and handle not in self._over:
            with contextlib.suppress(asyncio.TimeoutError):
                data = await asyncio.wait_for(self.output.get(), 0.01)
        output = ProcessOutput(self._position, data)
        self._position += len(data)
        return output

    @override
    async def pty_write(self, handle: PtyHandle, data: bytes) -> None:
        self.written.append(data)

    @override
    async def pty_resize(self, handle: PtyHandle, cols: int, rows: int) -> None:
        self.resized.append((cols, rows))

    @override
    async def pty_detach(self, handle: PtyHandle) -> None:
        self.events.append(("detach", handle))
        self.end(handle)

    @override
    async def pty_close(self, handle: PtyHandle) -> bool:
        self.events.append(("close", handle))
        self.end(handle)
        return True
