"""QEMU display desktops (Windows guests): RFB control, proxy and session rules."""

from __future__ import annotations

import asyncio
import base64
import struct
import tempfile
import unittest
import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import asyncssh
import pytest
import structlog.testing
from typing_extensions import override

from src.config import RunnerSettings
from src.interfaces.desktop_proxy import DesktopLookups, DesktopProxy, QemuDisplays
from src.models import DesktopSession, WorkspaceInfo
from src.runtime.base import GuestCommand
from src.runtime.display_stream import DisplayStream, novnc_file
from src.runtime.qemu.display import RFBClient, RFBError
from src.runtime.qemu.guest_os import GuestOS, LinuxGuest, WindowsGuest
from src.service import WorkspaceService
from src.services.capture_fence import CaptureFence
from tests.support.interface import ProxyEvents
from tests.support.runtime import FakeRuntime


class FakeQemuDisplay:
    """An RFB 3.8 server speaking the handshake of QEMU's VNC display."""

    def __init__(self, *, security: bytes = b"\x01"):
        self.security = security

    async def serve(self, reader, writer) -> None:
        writer.write(b"RFB 003.008\n")
        await reader.readexactly(12)
        writer.write(bytes([len(self.security)]) + self.security)
        if not self.security:
            writer.write(struct.pack(">I", 4) + b"nope")
            writer.close()
            return
        await reader.readexactly(1)
        writer.write(struct.pack(">I", 0))
        await reader.readexactly(1)
        name = b"windows"
        writer.write(struct.pack(">HH16xI", 1280, 800, len(name)) + name)
        await writer.drain()
        try:
            await reader.read()
        finally:
            writer.close()


@asynccontextmanager
async def _connected(server: FakeQemuDisplay):
    listener = await asyncio.start_server(server.serve, "127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        yield reader, writer
    finally:
        writer.close()
        listener.close()
        await listener.wait_closed()


async def test_handshake_reads_the_display_geometry() -> None:
    async with _connected(FakeQemuDisplay()) as (reader, writer):
        client = RFBClient(reader, writer)
        await client.handshake()
        assert (client.width, client.height, client.name) == (1280, 800, "windows")


async def test_display_that_requires_authentication_is_refused() -> None:
    for security in (b"\x02", b""):
        async with _connected(FakeQemuDisplay(security=security)) as (reader, writer):
            with pytest.raises(RFBError):
                await RFBClient(reader, writer).handshake()


async def test_proxy_forwards_viewer_bytes_to_the_qemu_display() -> None:
    frames: asyncio.Queue[tuple[str, dict[str, str]]] = asyncio.Queue()

    async def emit(event: str, payload: dict[str, str]) -> None:
        await frames.put((event, payload))

    server_bytes: asyncio.Queue[bytes] = asyncio.Queue()

    async def serve(reader, writer):
        writer.write(b"RFB 003.008\n")
        await writer.drain()
        await server_bytes.put(await reader.readexactly(12))
        writer.close()

    listener = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]

    async def open_display(_):
        return DisplayStream(*await asyncio.open_connection("127.0.0.1", port))

    events = ProxyEvents(emit=AsyncMock(side_effect=emit))
    proxy = DesktopProxy(
        DesktopLookups(
            lambda _: pytest.fail("Windows desktops never dial the guest"),
            lambda workspace_id: DesktopSession(workspace_id, "guest", generation=3),
        ),
        events,
        CaptureFence(),
        displays=QemuDisplays(
            kind=AsyncMock(return_value="qemu"), open=open_display, file=novnc_file
        ),
        max_frame_bytes=8 * 1024 * 1024,
    )
    workspace = uuid.uuid4()
    try:
        page = await proxy.fetch_http(workspace, "/vnc.html")
        assert page["status"] == 200
        body = page["body"]
        assert isinstance(body, str)
        assert base64.b64decode(body) == novnc_file("/vnc.html")
        assert (await proxy.fetch_http(workspace, "/nope.js"))["status"] == 404

        assert await proxy.open_tunnel(workspace, "t1", ["binary"]) == {
            "ok": True,
            "subprotocol": "binary",
        }
        event, payload = await asyncio.wait_for(frames.get(), 2)
        assert event == "desktop:proxy_ws_frame"
        assert base64.b64decode(payload["data"]) == b"RFB 003.008\n"
        await proxy.send(
            "t1", data=base64.b64encode(b"RFB 003.008\n").decode(), encoding="base64"
        )
        assert await asyncio.wait_for(server_bytes.get(), 2) == b"RFB 003.008\n"
        event, payload = await asyncio.wait_for(frames.get(), 2)
        assert event == "desktop:proxy_ws_closed"
    finally:
        listener.close()
        await listener.wait_closed()


async def test_guest_desktops_keep_their_upstream_and_files() -> None:
    proxy = DesktopProxy(
        DesktopLookups(lambda _: "10.0.0.5", lambda _: None),
        ProxyEvents(connected=False),
        displays=QemuDisplays(
            kind=AsyncMock(return_value="guest"),
            open=AsyncMock(side_effect=AssertionError("no QEMU display")),
            file=novnc_file,
        ),
        max_frame_bytes=8 * 1024 * 1024,
    )
    assert await proxy._display_stream(uuid.uuid4()) is None


class _Runtime(FakeRuntime):
    def __init__(self, server: FakeQemuDisplay | None):
        self.guest_commands: list[GuestCommand] = []
        self.server = server
        self.display_sizes: list[tuple[int, int]] = []
        self.clipboard = "guest clipboard"
        self.clipboard_calls: list[tuple[str, str, bool]] = []
        self.clipboard_fails = False

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        self.guest_commands.append(command)
        raise AssertionError("no guest exec")

    async def desktop_kind(self, instance_id: str) -> str:
        return "qemu"

    async def open_display(
        self, instance_id: str
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        raise AssertionError("no viewer stream")

    async def set_display_size(self, instance_id: str, width: int, height: int) -> bool:
        self.display_sizes.append((width, height))
        return True

    async def guest_clipboard(self, instance_id, action, text="", *, shift=False):
        self.clipboard_calls.append((action, text, shift))
        if self.clipboard_fails:
            raise RuntimeError("Guest session task did not answer")
        if action == "write":
            self.clipboard = text
            return ""
        return self.clipboard

    @asynccontextmanager
    async def display_client(self, instance_id: str):
        if self.server is None:
            raise OSError("display unavailable")
        async with _connected(self.server) as (reader, writer):
            client = RFBClient(reader, writer)
            await client.handshake()
            yield client


class WindowsDesktopSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = FakeQemuDisplay()
        self.runtime = _Runtime(self.server)
        self.state_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.state_dir.cleanup)
        self.service = WorkspaceService(
            self.runtime,
            RunnerSettings.model_validate({"state_dir": self.state_dir.name}),
        )
        self.service.configure_desktop_leases(self.state_dir.name, "windows-epoch")
        self.workspace_id = uuid.uuid4()
        self.service.registry._cache[self.workspace_id] = WorkspaceInfo(
            self.workspace_id, "guest", "running"
        )
        self.desktop = self.service.desktop

    async def test_session_starts_and_stops_without_guest_commands(self):
        session = await self.desktop._ensure_desktop_process_locked(
            self.workspace_id, width=1600, height=900
        )
        assert session.workspace_id == self.workspace_id
        assert self.runtime.display_sizes == [(1600, 900)]
        await self.desktop._verify_binding(self.workspace_id)
        await self.desktop._stop_desktop_process(
            self.workspace_id, expected_session=session
        )
        assert self.desktop.get_desktop_session(self.workspace_id) is None
        assert self.runtime.guest_commands == []
        assert await self.desktop.desktop_kind(self.workspace_id) == "qemu"

    async def test_unreachable_display_is_not_live(self):
        self.runtime.server = None
        assert not await self.desktop._is_desktop_session_live(self.workspace_id)
        with pytest.raises(RuntimeError):
            await self.desktop._verify_binding(self.workspace_id)
        with pytest.raises(RuntimeError):
            await self.desktop._ensure_desktop_process_locked(self.workspace_id)

    async def test_clipboard_runs_in_the_guest_session(self):
        await self.desktop.write_desktop_clipboard(self.workspace_id, "to windows 🧪")
        assert (
            await self.desktop.read_desktop_clipboard(self.workspace_id)
            == "to windows 🧪"
        )
        await self.desktop.read_desktop_clipboard(
            self.workspace_id, copy_selection=True, shift=True
        )
        assert self.runtime.clipboard_calls == [
            ("write", "to windows 🧪", False),
            ("read", "", False),
            ("copy", "", True),
        ]
        assert self.runtime.guest_commands == []

    async def test_clipboard_failures_are_reported_without_details(self):
        self.runtime.clipboard_fails = True
        with structlog.testing.capture_logs() as logs:
            with pytest.raises(
                RuntimeError, match=r"^Failed to write desktop clipboard$"
            ):
                await self.desktop.write_desktop_clipboard(self.workspace_id, "x")
            with pytest.raises(
                RuntimeError, match=r"^Failed to read desktop clipboard$"
            ):
                await self.desktop.read_desktop_clipboard(self.workspace_id)
        # PY-runner-2: the guest's details stay in the runner log only.
        assert [(e["event"], e["log_level"], e["exc_info"]) for e in logs] == [
            ("desktop_clipboard_failed", "warning", True)
        ] * 2

    async def test_recording_is_refused(self):
        with pytest.raises(ValueError, match="Desktop recording is not available"):
            await self.desktop._managed_record_start(self.workspace_id, {})


def test_isolated_windows_agents_keep_machine_variables() -> None:
    """Native agents need SystemDrive & co.; the isolated home is their profile."""
    from src.runtime.agent_env import WINDOWS_SYSTEM_ENV
    from src.runtime.managed_process import MANAGED_CODE

    for name in ("SYSTEMDRIVE", "SYSTEMROOT", "PROGRAMDATA", "PROGRAMFILES", "TEMP"):
        assert name in WINDOWS_SYSTEM_ENV
    assert not any(
        marker in name
        for name in WINDOWS_SYSTEM_ENV
        for marker in ("KEY", "TOKEN", "SECRET", "PASSWORD", "PATH")
        if name != "PATHEXT"
    )
    assert f"WINDOWS_SYSTEM_ENV = {WINDOWS_SYSTEM_ENV!r}" in MANAGED_CODE
    assert "child_env.update(USERPROFILE=profile_dir" in MANAGED_CODE
    compile(MANAGED_CODE, "managed", "exec")


@pytest.mark.asyncio
async def test_session_task_requests_run_one_at_a_time() -> None:
    """A task has one request file: concurrent requests must not overlap."""
    from src.runtime.qemu.runtime import QemuRuntime

    runtime = QemuRuntime.__new__(QemuRuntime)
    active = 0
    peak = 0

    async def exec_with_input(
        instance_id, command, data, workdir=None, *, max_output: int
    ):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        if "display.json" in command[-1]:
            return 0, "0", ""
        return 0, '{"ok": true, "text": "", "error": ""}', ""

    async def resolve_guest(instance_id: str) -> GuestOS:
        return WindowsGuest()

    runtime.exec_with_input = exec_with_input
    runtime._resolve_guest = resolve_guest
    results = await asyncio.gather(
        *(runtime.guest_clipboard("ws-1", "read") for _ in range(4)),
        runtime.set_display_size("ws-1", 1280, 720),
    )
    assert results == ["", "", "", "", True]
    # Clipboard requests queue behind each other; the display task is separate.
    assert peak == 2


class _ConsoleSession:
    """``exec_with_input`` of a QEMU runtime: records requests, scripted answers."""

    def __init__(self, answer: tuple[int, str] | BaseException) -> None:
        self.answer = answer
        self.requests: list[tuple[str, list[str], bytes]] = []

    async def __call__(
        self,
        instance_id: str,
        command: list[str],
        data: bytes,
        workdir: str | None = None,
        *,
        max_output: int,
    ) -> tuple[int, str, str]:
        self.requests.append((instance_id, command, data))
        if isinstance(self.answer, BaseException):
            raise self.answer
        code, stdout = self.answer
        return code, stdout, ""


def _display_runtime(session: _ConsoleSession, guest: GuestOS):
    from src.runtime.qemu.runtime import QemuRuntime

    runtime = QemuRuntime.__new__(QemuRuntime)

    async def resolve_guest(instance_id: str) -> GuestOS:
        return guest

    runtime.exec_with_input = session
    runtime._resolve_guest = resolve_guest
    return runtime


@pytest.mark.parametrize(("answer", "applied"), [("0\n", True), ("1\n", False)])
async def test_display_size_runs_in_the_windows_console_session(answer, applied):
    session = _ConsoleSession((0, answer))
    runtime = _display_runtime(session, WindowsGuest())
    with structlog.testing.capture_logs() as logs:
        assert await runtime.set_display_size("ws-1", 1280, 720) is applied
    [(instance_id, command, request)] = session.requests
    assert instance_id == "ws-1"
    assert command[:2] == ["sh", "-c"]
    assert "schtasks.exe /run /tn 'OpenCuria Display'" in command[2]
    assert request == b'{"width": 1280, "height": 720}'
    # An unsupported mode keeps the current size: answered, but not applied.
    assert logs == [
        {
            "event": "vm_display_size",
            "log_level": "info",
            "instance_id": "ws-1",
            "width": 1280,
            "height": 720,
            "applied": applied,
        }
    ]


async def test_guest_served_desktops_never_resize_through_the_console():
    session = _ConsoleSession((0, "0"))
    runtime = _display_runtime(session, LinuxGuest())
    assert await runtime.set_display_size("ws-1", 1280, 720) is False
    assert session.requests == []


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ((1, "0"), "RuntimeError"),
        ((0, "  \n"), "RuntimeError"),
        (ConnectionResetError("guest went away"), "ConnectionResetError"),
        (asyncssh.ChannelOpenError(2, "open failed"), "ChannelOpenError"),
        (asyncio.TimeoutError(), "TimeoutError"),
    ],
)
async def test_a_failed_console_session_task_keeps_the_size(answer, error):
    """No answer, no SSH or a timeout: best effort, logged by type only."""
    runtime = _display_runtime(_ConsoleSession(answer), WindowsGuest())
    with structlog.testing.capture_logs() as logs:
        assert await runtime.set_display_size("ws-1", 1280, 720) is False
    assert logs == [
        {
            "event": "vm_display_size_failed",
            "log_level": "warning",
            "instance_id": "ws-1",
            "error": error,
        }
    ]


async def test_unexpected_console_session_errors_propagate():
    runtime = _display_runtime(_ConsoleSession(KeyError("bug")), WindowsGuest())
    with structlog.testing.capture_logs() as logs, pytest.raises(KeyError):
        await runtime.set_display_size("ws-1", 1280, 720)
    assert logs == []
