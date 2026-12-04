"""QEMU-served desktops: display sockets, console session tasks, clipboard."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import socket
import struct
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from functools import cached_property

import asyncssh
import libvirt
import structlog

from src.runtime.base import CLIPBOARD_OUTPUT_LIMIT
from src.runtime.json_values import is_json_object

from .guest_exec import QemuGuestExec
from .guest_os import WINDOWS_STATE_DIR

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class _SessionTask:
    """A scheduled task in the Windows console session and its exchange files."""

    name: str
    request_name: str
    result_name: str
    timeout: float = 15

    def command(self) -> str:
        """Shell command: store the request, run the task, print its result."""
        state = WINDOWS_STATE_DIR
        polls = int(self.timeout / 0.2)
        return (
            f"umask 077 && rm -f {state}/{self.result_name}"
            f" && cat > {state}/{self.request_name}.tmp"
            f" && mv -f {state}/{self.request_name}.tmp {state}/{self.request_name}"
            f" && MSYS2_ARG_CONV_EXCL='*' schtasks.exe /run /tn '{self.name}'"
            " >/dev/null"
            f" && for _ in $(seq {polls}); do [ -s {state}/{self.result_name} ]"
            " && break; sleep 0.2; done"
            f" && cat {state}/{self.result_name} && rm -f {state}/{self.result_name}"
        )


_DISPLAY_TASK = _SessionTask(
    "OpenCuria Display", "display.json", "display.result", timeout=45
)
_CLIPBOARD_TASK = _SessionTask(
    "OpenCuria Clipboard", "clipboard.request", "clipboard.result"
)
#: Failures of a guest session task: no SSH, no answer, or a timeout.
_SESSION_TASK_ERRORS = (RuntimeError, OSError, asyncssh.Error, asyncio.TimeoutError)


class QemuDisplay(QemuGuestExec):
    """Reach the console of guests whose desktop QEMU serves."""

    async def desktop_kind(self, instance_id: str) -> str:
        """Return where a guest's desktop is served (``guest`` or ``qemu``)."""
        return (await self._resolve_guest(instance_id)).desktop

    async def open_display(
        self, instance_id: str
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Open a stream to QEMU's display of a running guest.

        libvirt hands over a connected socket, so no VNC port is ever listening
        on the host and no other process can reach the display.
        """

        def open_fd() -> int:
            domain = self._get_domain(instance_id)
            return domain.openGraphicsFD(0, libvirt.VIR_DOMAIN_OPEN_GRAPHICS_SKIPAUTH)

        fd = await asyncio.to_thread(open_fd)
        sock = socket.socket(fileno=fd)
        try:
            return await asyncio.open_connection(sock=sock)
        except BaseException:
            sock.close()
            raise

    @cached_property
    def _session_task_locks(self) -> dict[tuple[str, str], asyncio.Lock]:
        """(instance ID, task name) -> lock serializing that task's requests."""
        return {}

    async def _session_task(
        self, instance_id: str, task: _SessionTask, request: bytes
    ) -> str:
        """Run a guest task in root's console session and return its result.

        Desktop size and clipboard belong to the logged-on session, which SSH
        commands cannot reach. The request travels on stdin (clipboard text is
        never part of a command line); the task writes its result file. Each
        task has one request file, so its requests run one at a time.
        """
        key = (instance_id, task.name)
        lock = self._session_task_locks.setdefault(key, asyncio.Lock())
        async with lock:
            code, stdout, _ = await asyncio.wait_for(
                self.exec_with_input(
                    instance_id,
                    ["sh", "-c", task.command()],
                    request,
                    # Results carry base64 clipboard text inside a JSON envelope.
                    max_output=CLIPBOARD_OUTPUT_LIMIT * 2,
                ),
                task.timeout + 15,
            )
        if code != 0 or not stdout.strip():
            raise RuntimeError(f"Guest session task {task.name!r} did not answer")
        return stdout.strip()

    async def set_display_size(self, instance_id: str, width: int, height: int) -> bool:
        """Ask a Windows guest to switch its console to ``width`` x ``height``.

        Best effort: unsupported modes keep the current size.
        """
        if (await self._resolve_guest(instance_id)).desktop != "qemu":
            return False
        request = json.dumps({"width": int(width), "height": int(height)}).encode()
        try:
            result = await self._session_task(instance_id, _DISPLAY_TASK, request)
        except _SESSION_TASK_ERRORS as exc:
            logger.warning(
                "vm_display_size_failed",
                instance_id=instance_id,
                error=type(exc).__name__,
            )
            return False
        applied = result == "0"
        logger.info(
            "vm_display_size",
            instance_id=instance_id,
            width=width,
            height=height,
            applied=applied,
        )
        return applied

    async def guest_clipboard(
        self, instance_id: str, action: str, text: str = "", *, shift: bool = False
    ) -> str:
        """Read, write or copy-and-read the console clipboard of a Windows guest."""
        if action not in ("read", "write", "copy"):
            raise ValueError("Unknown clipboard action")
        request = json.dumps(
            {
                "action": action,
                "text": base64.b64encode(text.encode()).decode("ascii"),
                "shift": bool(shift),
            }
        ).encode()
        raw = await self._session_task(instance_id, _CLIPBOARD_TASK, request)
        result = json.loads(raw)
        if not is_json_object(result) or not result.get("ok"):
            raise RuntimeError("Guest clipboard operation failed")
        return (
            base64.b64decode(result.get("text") or "")
            .decode("utf-8", "replace")
            .replace("\r\n", "\n")
        )

    @contextlib.asynccontextmanager
    async def display_client(self, instance_id: str) -> AsyncGenerator[RFBClient, None]:
        """Yield a negotiated RFB control connection to QEMU's display."""
        reader, writer = await self.open_display(instance_id)
        client = RFBClient(reader, writer)
        try:
            await asyncio.wait_for(client.handshake(), 10)
            yield client
        finally:
            await client.close()


_VERSION = b"RFB 003.008\n"
_SECURITY_NONE = 1


class RFBError(RuntimeError):
    """The display did not speak the expected RFB protocol."""


class RFBClient:
    """One shared, view-only control connection to a QEMU VNC server.

    Windows guests have no desktop server inside the VM: QEMU's VNC server
    shows the console, reached only through a libvirt-provided socket
    (``virDomainOpenGraphicsFD``), never over TCP. Viewer traffic is forwarded
    as raw bytes; the runner needs this handshake only to prove the display is
    live.
    """

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._reader = reader
        self._writer = writer
        self.width = 0
        self.height = 0
        self.name = ""

    async def handshake(self) -> None:
        """Negotiate RFB 3.8 without authentication as a shared client."""
        banner = await self._reader.readexactly(12)
        if not banner.startswith(b"RFB 003."):
            raise RFBError("Display did not send an RFB banner")
        self._writer.write(_VERSION)
        count = (await self._reader.readexactly(1))[0]
        if count == 0:
            length = struct.unpack(">I", await self._reader.readexactly(4))[0]
            await self._reader.readexactly(min(length, 4096))
            raise RFBError("Display refused the connection")
        types = await self._reader.readexactly(count)
        if _SECURITY_NONE not in types:
            raise RFBError("Display requires authentication")
        self._writer.write(bytes([_SECURITY_NONE]))
        if struct.unpack(">I", await self._reader.readexactly(4))[0] != 0:
            raise RFBError("Display rejected the connection")
        self._writer.write(b"\x01")  # shared: never disconnect viewers
        header = await self._reader.readexactly(24)
        self.width, self.height = struct.unpack(">HH", header[:4])
        name_length = struct.unpack(">I", header[20:24])[0]
        self.name = (await self._reader.readexactly(min(name_length, 4096))).decode(
            "utf-8", "replace"
        )

    async def close(self) -> None:
        """Close the connection without waiting for the server."""
        self._writer.close()
        with contextlib.suppress(OSError, asyncio.TimeoutError):
            await asyncio.wait_for(self._writer.wait_closed(), 2)
