"""A PTY runtime double whose reads block until the PTY is closed."""

from __future__ import annotations

import asyncio
import contextlib

from typing_extensions import override

from src.runtime.base import PtyHandle, PtyLaunch
from tests.support.runtime import FakeRuntime


class PtyRuntime(FakeRuntime):
    """Fake PTY runtime whose reads block until the PTY is closed."""

    def __init__(self) -> None:
        self.events: list[tuple[str, PtyHandle]] = []
        self.output: asyncio.Queue[bytes] = asyncio.Queue()
        self.written: list[bytes] = []

    @override
    async def workspace_exists(self, instance_id: str) -> bool:
        return True

    @override
    async def exec_pty(
        self, instance_id: str, launch: PtyLaunch | None = None
    ) -> PtyHandle:
        handle = PtyHandle(instance_id=instance_id, handle=object())
        self.events.append(("open", handle))
        return handle

    @override
    async def pty_read(self, handle: PtyHandle, size: int = 4096) -> bytes:
        while not handle.closed:
            with contextlib.suppress(asyncio.TimeoutError):
                return await asyncio.wait_for(self.output.get(), 0.01)
        return b""

    @override
    async def pty_write(self, handle: PtyHandle, data: bytes) -> None:
        self.written.append(data)

    @override
    async def pty_resize(self, handle: PtyHandle, cols: int, rows: int) -> None:
        return None

    @override
    async def pty_close(self, handle: PtyHandle) -> None:
        handle.closed = True
        self.events.append(("close", handle))
