"""A real headless Chrome for tests, driven through the backend's DevTools client.

A loopback stream stands in for the runner's ``open_tcp``; tests that need a
browser skip themselves where Google Chrome is missing.
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import tempfile
import time
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
from typing_extensions import override

from apps.harness.access.base import WorkspaceByteStream
from apps.harness.browser.cdp import CdpConnection, CdpObject
from tests.apps.harness.support.fakes import FakeAccessor

_CANDIDATES = ("/opt/google/chrome/google-chrome", "google-chrome", "chromium")
CHROME = next((path for name in _CANDIDATES if (path := shutil.which(name))), None)


class _Loopback(WorkspaceByteStream):
    """A TCP connection on this machine in the shape of a workspace stream."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        super().__init__("ws", "loopback")
        self.reader, self.writer = reader, writer

    @override
    async def receive(self) -> bytes:
        return await self.reader.read(65536)

    @override
    async def send(self, data: bytes) -> None:
        self.writer.write(data)
        await self.writer.drain()

    @override
    async def send_eof(self) -> None:
        self.writer.write_eof()

    @override
    async def aclose(self) -> None:
        self.writer.close()

    @override
    async def wait_closed(self) -> int | None:
        return 0


class ChromeAccessor(FakeAccessor):
    """Tunnels ``open_tcp`` of the DevTools port to the local Chrome."""

    def __init__(self, port: int) -> None:
        super().__init__()
        self.port = port

    @override
    async def open_tcp(
        self,
        host: str,
        port: int,
        *,
        tls: bool = False,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> WorkspaceByteStream:
        return _Loopback(*await asyncio.open_connection("127.0.0.1", self.port))


@contextlib.asynccontextmanager
async def _chrome_port(*arguments: str) -> AsyncGenerator[int]:
    """Run Chrome with a fresh profile and yield its DevTools port."""
    if CHROME is None:
        pytest.skip("Real browser test needs Google Chrome")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        process = await asyncio.create_subprocess_exec(
            CHROME,
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            f"--user-data-dir={profile}",
            "--remote-debugging-port=0",
            *arguments,
            "about:blank",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        active = Path(profile) / "DevToolsActivePort"
        try:
            deadline = time.monotonic() + 30
            while not active.exists() or not active.read_text().strip():
                if process.returncode is not None or time.monotonic() > deadline:
                    pytest.fail("Chrome did not open DevTools")
                await asyncio.sleep(0.1)
            yield int(active.read_text().splitlines()[0])
        finally:
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 10)
                except TimeoutError:
                    process.kill()
                    await process.wait()


@contextlib.asynccontextmanager
async def chrome_devtools(*arguments: str) -> AsyncGenerator[CdpConnection]:
    """Run Chrome with extra *arguments* and yield a DevTools connection to it."""
    async with _chrome_port(*arguments) as port:
        connection = await CdpConnection.open(ChromeAccessor(port))
        try:
            yield connection
        finally:
            await connection.aclose()


async def open_tab(cdp: CdpConnection, url: str) -> str:
    """Open *url* in the only tab and return the tab's DevTools session."""
    targets = await cdp.call("Target.getTargets")
    for info in targets["targetInfos"]:
        if info["type"] == "page":
            await cdp.call("Target.closeTarget", {"targetId": info["targetId"]})
    created = await cdp.call("Target.createTarget", {"url": url})
    attached = await cdp.call(
        "Target.attachToTarget", {"targetId": created["targetId"], "flatten": True}
    )
    return str(attached["sessionId"])


async def evaluate(cdp: CdpConnection, session: str, expression: str) -> Any:
    """Return the JSON value of a script *expression* in the page.

    Raises:
        CdpError: The page does not answer, e.g. because its scripts never end.
    """
    result: CdpObject = await cdp.call(
        "Runtime.evaluate",
        {"expression": expression, "returnByValue": True},
        session_id=session,
    )
    return result["result"].get("value")
