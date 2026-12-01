"""Desktop actions and clipboard for the harness and viewers."""

from __future__ import annotations

import asyncio
import base64
import uuid
from typing import Any

from src.models import DesktopSession
from src.runtime.base import CLIPBOARD_OUTPUT_LIMIT, COMMAND_OUTPUT_LIMIT
from src.runtime.display_stream import DisplayStream
from src.services.capture_fence import live_interaction

from .clipboard_selection import build_guest_command
from .lease_store import DesktopInputBusyError
from .leases import DesktopLeases


class DesktopManager(DesktopLeases):
    """Own desktop processes, leases, recordings, actions and clipboard.

    Runtime backends and workspace lookup functions are injected by the
    runner composition root.
    """

    @live_interaction
    async def desktop_action(
        self,
        workspace_id: uuid.UUID,
        action: str,
        args: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Manage desktop leases, input ownership, and recordings."""
        payload = args or {}

        if action == "activate":
            if payload.get("kind") == "agent":
                raise ValueError("Agent desktop leases are process ownership only")
            raise ValueError("Desktop lease activation is only supported through hold")
        if action == "hold" and payload.get("kind") == "agent":
            raise ValueError("Agent desktop leases are process ownership only")

        if action in {
            "binding",
            "reserve",
            "renew",
            "lease_status",
            "hold",
            "unhold",
            "release",
        }:
            return await self._lease_action(workspace_id, action, payload)

        if action in {"input_acquire", "input_release"}:
            if payload.get("epoch") != self.epoch:
                raise ValueError("Stale desktop input epoch")
            lock = await self._desktop_lock(workspace_id)
            async with lock:
                if self.capture_fence is not None:
                    self.capture_fence.check_current(workspace_id)
                try:
                    fence = await self.lease_store.input_ownership(
                        str(workspace_id),
                        str(payload.get("lease_id", "")),
                        self.epoch,
                        payload.get("revision", 1),
                        acquire=action == "input_acquire",
                        activation_revision=payload.get("activation_revision"),
                    )
                except DesktopInputBusyError:
                    return {"ok": False, "busy": True}
                return {
                    "ok": True,
                    "input_generation": fence,
                    "generation": self.get_desktop_generation(workspace_id),
                }

        if action == "record_start":
            if not await self._is_desktop_session_live(workspace_id):
                raise RuntimeError("Desktop session is not active")
            return await self._managed_record_start(workspace_id, payload)

        if action == "record_stop":
            return await self._managed_record_stop(workspace_id, payload)

        raise ValueError(f"Unknown desktop action: {action}")

    @live_interaction
    async def write_desktop_clipboard(self, workspace_id: uuid.UUID, text: str) -> None:
        """Write plain text into the desktop clipboard inside the workspace VM."""
        if (display := await self._qemu_display(workspace_id)) is not None:
            info = self._get_cached(workspace_id)
            try:
                await display.guest_clipboard(info.instance_id, "write", text)
            except Exception:
                raise RuntimeError("Failed to write desktop clipboard") from None
            return
        if not await self._is_desktop_session_live(workspace_id):
            raise RuntimeError("Desktop session is not active")

        info = self._get_cached(workspace_id)
        runtime = self._get_runtime(workspace_id)
        encoded_text = base64.b64encode(text.encode("utf-8")).decode("ascii")
        command = (
            "set -e;"
            "TOOL='';"
            "if command -v xsel >/dev/null 2>&1; then TOOL='xsel'; "
            "elif command -v xclip >/dev/null 2>&1; then TOOL='xclip'; "
            "elif command -v apt-get >/dev/null 2>&1; then "
            "apt-get update >/tmp/opencuria-clipboard-apt.log 2>&1 && "
            "DEBIAN_FRONTEND=noninteractive apt-get install -y xclip xsel "
            ">>/tmp/opencuria-clipboard-apt.log 2>&1 || true; "
            "if command -v xsel >/dev/null 2>&1; then TOOL='xsel'; "
            "elif command -v xclip >/dev/null 2>&1; then TOOL='xclip'; fi; "
            "fi; "
            'if [ -z "$TOOL" ]; then '
            "echo 'clipboard tool missing' >&2; exit 127; fi; "
            f"printf %s '{encoded_text}' | base64 -d | "
            "if [ \"$TOOL\" = 'xsel' ]; then "
            "DISPLAY=:1 xsel --clipboard --input; "
            "else DISPLAY=:1 timeout 3 xclip -selection clipboard -in "
            ">/dev/null 2>&1 || true; fi"
        )
        exit_code, output = await runtime.exec_command_wait(
            info.instance_id,
            ["sh", "-lc", command],
            env={"HOME": "/root", "DISPLAY": ":1"},
            max_output=COMMAND_OUTPUT_LIMIT,
        )
        if exit_code != 0:
            raise RuntimeError(f"Failed to write desktop clipboard: {output}")

    async def _copy_selection_desktop_clipboard(
        self, workspace_id: uuid.UUID, *, shift: bool
    ) -> str:
        """Copy the current browser selection and return only its fresh text."""
        lock = await self._desktop_lock(workspace_id)
        async with lock:
            if self.capture_fence is not None:
                self.capture_fence.check_current(workspace_id)

            session = self._desktop_sessions.get(workspace_id)
            if session is not None and session.computeruse_run_ids:
                raise RuntimeError("Clipboard copy is unavailable during computer use")

            rows = await self.lease_store.list_unfinished(str(workspace_id))
            if any(
                row["kind"] in {"agent", "computeruse"}
                and row["state"] in {"reserved", "held", "closing"}
                for row in rows
            ):
                raise RuntimeError("Clipboard copy is unavailable during computer use")

            if (display := await self._qemu_display(workspace_id)) is not None:
                info = self._get_cached(workspace_id)
                try:
                    return await display.guest_clipboard(
                        info.instance_id, "copy", shift=shift
                    )
                except Exception:
                    raise RuntimeError("Failed to copy desktop selection") from None
            if not await self._is_desktop_session_live(workspace_id):
                raise RuntimeError("Desktop session is not active")
            if self.capture_fence is not None:
                self.capture_fence.check_current(workspace_id)

            command = build_guest_command(shift=shift)
            try:
                exit_code, output = await asyncio.wait_for(
                    self._exec_desktop_shell(workspace_id, command), timeout=3.0
                )
            except asyncio.TimeoutError:
                raise RuntimeError("Failed to copy desktop selection") from None
            except Exception:
                raise RuntimeError("Failed to copy desktop selection") from None
            if exit_code != 0:
                raise RuntimeError("Failed to copy desktop selection")
            return output

    @live_interaction
    async def read_desktop_clipboard(
        self,
        workspace_id: uuid.UUID,
        *,
        copy_selection: bool = False,
        shift: bool = False,
    ) -> str:
        """Read clipboard text, optionally atomically copying the current selection."""
        if type(copy_selection) is not bool:
            raise ValueError("copy_selection must be a boolean")
        if type(shift) is not bool:
            raise ValueError("shift must be a boolean")
        if copy_selection:
            return await self._copy_selection_desktop_clipboard(
                workspace_id, shift=shift
            )
        if shift:
            raise ValueError("shift requires copy_selection")
        if (display := await self._qemu_display(workspace_id)) is not None:
            info = self._get_cached(workspace_id)
            try:
                return await display.guest_clipboard(info.instance_id, "read")
            except Exception:
                raise RuntimeError("Failed to read desktop clipboard") from None
        if not await self._is_desktop_session_live(workspace_id):
            raise RuntimeError("Desktop session is not active")

        info = self._get_cached(workspace_id)
        runtime = self._get_runtime(workspace_id)
        command = (
            "set -e;"
            "TOOL='';"
            "if command -v xclip >/dev/null 2>&1; then TOOL='xclip'; "
            "elif command -v xsel >/dev/null 2>&1; then TOOL='xsel'; "
            "elif command -v apt-get >/dev/null 2>&1; then "
            "apt-get update >/tmp/opencuria-clipboard-apt.log 2>&1 && "
            "DEBIAN_FRONTEND=noninteractive apt-get install -y xclip xsel "
            ">>/tmp/opencuria-clipboard-apt.log 2>&1 || true; "
            "if command -v xclip >/dev/null 2>&1; then TOOL='xclip'; "
            "elif command -v xsel >/dev/null 2>&1; then TOOL='xsel'; fi; "
            "fi; "
            'if [ -z "$TOOL" ]; then '
            "echo 'clipboard tool missing' >&2; exit 127; fi; "
            "if [ \"$TOOL\" = 'xclip' ]; then "
            "DISPLAY=:1 xclip -selection clipboard -o 2>/dev/null || true; "
            "else DISPLAY=:1 xsel --clipboard --output 2>/dev/null || true; fi"
        )
        exit_code, output = await runtime.exec_command_wait(
            info.instance_id,
            ["sh", "-lc", command],
            env={"HOME": "/root", "DISPLAY": ":1"},
            max_output=CLIPBOARD_OUTPUT_LIMIT,
        )
        if exit_code != 0:
            raise RuntimeError(f"Failed to read desktop clipboard: {output}")
        return output

    def get_desktop_session(self, workspace_id: uuid.UUID) -> DesktopSession | None:
        """Return the active desktop session if any."""
        return self._desktop_sessions.get(workspace_id)

    async def desktop_kind(self, workspace_id: uuid.UUID) -> str:
        """Return where the workspace desktop is served (``guest`` or ``qemu``)."""
        return "qemu" if await self._qemu_display(workspace_id) is not None else "guest"

    async def open_display(self, workspace_id: uuid.UUID) -> DisplayStream:
        """Open a viewer stream to QEMU's display of the workspace."""
        runtime = await self._qemu_display(workspace_id)
        if runtime is None:
            raise RuntimeError("Workspace desktop is not a QEMU display")
        reader, writer = await runtime.open_display(
            self._get_cached(workspace_id).instance_id
        )
        return DisplayStream(reader, writer)

    def get_desktop_guest_ip(self, workspace_id: uuid.UUID) -> str:
        """Get the upstream IP address for the workspace desktop proxy."""
        info = self._get_cached(workspace_id)
        runtime = self._get_runtime(workspace_id)
        if not hasattr(runtime, "get_guest_ip"):
            raise RuntimeError("Runtime does not support desktop proxy")
        return runtime.get_guest_ip(info.instance_id, str(workspace_id))
