"""QEMU-served desktops: display sockets, console session tasks, clipboard."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import socket

import libvirt
import structlog

from ..base import CLIPBOARD_OUTPUT_LIMIT
from .guest_exec import QemuGuestExec
from .guest_os import WINDOWS_STATE_DIR
from .rfb import RFBClient

logger = structlog.get_logger(__name__)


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

    async def _session_task(
        self, instance_id: str, task: str, request_name: str, request: bytes,
        result_name: str, timeout: float = 15,
    ) -> str:
        """Run a guest task in root's console session and return its result.

        Desktop size and clipboard belong to the logged-on session, which SSH
        commands cannot reach. The request travels on stdin (clipboard text is
        never part of a command line); the task writes its result file. Each
        task has one request file, so its requests run one at a time.
        """
        if not hasattr(self, "_session_task_locks"):
            self._session_task_locks: dict[tuple[str, str], asyncio.Lock] = {}
        lock = self._session_task_locks.setdefault((instance_id, task), asyncio.Lock())
        async with lock:
            return await self._run_session_task(
                instance_id, task, request_name, request, result_name, timeout
            )

    async def _run_session_task(
        self, instance_id: str, task: str, request_name: str, request: bytes,
        result_name: str, timeout: float,
    ) -> str:
        state = WINDOWS_STATE_DIR
        polls = int(timeout / 0.2)
        command = (
            f"umask 077 && rm -f {state}/{result_name}"
            f" && cat > {state}/{request_name}.tmp"
            f" && mv -f {state}/{request_name}.tmp {state}/{request_name}"
            f" && MSYS2_ARG_CONV_EXCL='*' schtasks.exe /run /tn '{task}' >/dev/null"
            f" && for _ in $(seq {polls}); do [ -s {state}/{result_name} ] && break;"
            " sleep 0.2; done"
            f" && cat {state}/{result_name} && rm -f {state}/{result_name}"
        )
        code, stdout, _ = await asyncio.wait_for(
            self.exec_with_input(
                instance_id,
                ["sh", "-c", command],
                request,
                # Results carry base64 clipboard text inside a JSON envelope.
                max_output=CLIPBOARD_OUTPUT_LIMIT * 2,
            ),
            timeout + 15,
        )
        if code != 0 or not stdout.strip():
            raise RuntimeError(f"Guest session task {task!r} did not answer")
        return stdout.strip()

    async def set_display_size(self, instance_id: str, width: int, height: int) -> bool:
        """Ask a Windows guest to switch its console to ``width`` x ``height``.

        Best effort: unsupported modes keep the current size.
        """
        if (await self._resolve_guest(instance_id)).desktop != "qemu":
            return False
        try:
            result = await self._session_task(
                instance_id, "OpenCuria Display", "display.json",
                json.dumps({"width": int(width), "height": int(height)}).encode(),
                "display.result",
                timeout=45,
            )
        except Exception as exc:
            logger.warning(
                "vm_display_size_failed", instance_id=instance_id, error=type(exc).__name__
            )
            return False
        applied = result == "0"
        logger.info(
            "vm_display_size", instance_id=instance_id, width=width, height=height,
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
        raw = await self._session_task(
            instance_id, "OpenCuria Clipboard", "clipboard.request", request,
            "clipboard.result",
        )
        result = json.loads(raw)
        if not isinstance(result, dict) or not result.get("ok"):
            raise RuntimeError("Guest clipboard operation failed")
        return base64.b64decode(result.get("text") or "").decode("utf-8", "replace").replace(
            "\r\n", "\n"
        )

    @contextlib.asynccontextmanager
    async def display_client(self, instance_id: str):
        """Yield a negotiated RFB control connection to QEMU's display."""
        reader, writer = await self.open_display(instance_id)
        client = RFBClient(reader, writer)
        try:
            await asyncio.wait_for(client.handshake(), 10)
            yield client
        finally:
            await client.close()
