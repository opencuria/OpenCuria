"""Desktop actions and clipboard for the harness and viewers."""

from __future__ import annotations

import asyncio
import base64
import uuid
from collections.abc import Awaitable
from typing import TypeVar

import structlog

from src.models import DesktopSession
from src.runtime.base import CLIPBOARD_OUTPUT_LIMIT, COMMAND_OUTPUT_LIMIT
from src.runtime.display_stream import DisplayStream
from src.runtime.fencing import live_interaction
from src.runtime.json_values import JsonObject

from .clipboard_selection import build_guest_command
from .lease_store import DesktopInputBusyError, InputClaim
from .leases import DesktopLeases
from .process import DesktopState

logger = structlog.get_logger(__name__)

_T = TypeVar("_T")

#: Lease lifecycle actions handled by the lease coordinator.
_LEASE_ACTIONS = {
    "binding",
    "reserve",
    "renew",
    "lease_status",
    "hold",
    "unhold",
    "release",
}


async def _clipboard_call(operation: Awaitable[_T], failure: str) -> _T:
    """Await a guest clipboard step; a failure answers only *failure*.

    The caller's answer never carries guest error details; the runner log
    keeps them for diagnosis.
    """
    try:
        return await operation
    except Exception:
        logger.warning("desktop_clipboard_failed", failure=failure, exc_info=True)
        raise RuntimeError(failure) from None


class DesktopManager(DesktopLeases):
    """Own desktop processes, leases, recordings, actions and clipboard.

    Runtime backends and workspace lookup functions are injected by the
    runner composition root.
    """

    async def _input_action(
        self, workspace_id: uuid.UUID, payload: JsonObject, *, acquire: bool
    ) -> DesktopState:
        """Acquire or release the workspace input for a live lease.

        A viewer lease takes input over from agents (a user taking control);
        ``owned`` tells a releasing lease whether it still owned the input,
        and ``user_generation`` counts user takeovers.
        """
        if payload.get("epoch") != self.epoch:
            raise ValueError("Stale desktop input epoch")
        lock = await self._desktop_lock(workspace_id)
        async with lock:
            if self.capture_fence is not None:
                self.capture_fence.check_current(workspace_id)
            claim = InputClaim(
                workspace_id=str(workspace_id),
                lease_id=str(payload.get("lease_id", "")),
                epoch=self.epoch,
                revision=payload.get("revision", 1),
                activation_revision=payload.get("activation_revision"),
            )
            before = await self.lease_store.input_state(str(workspace_id))
            try:
                fence = await self.lease_store.input_ownership(claim, acquire=acquire)
            except DesktopInputBusyError as exc:
                return {"ok": False, "busy": True, "user_control": exc.user_control}
            after = await self.lease_store.input_state(str(workspace_id))
            return {
                "ok": True,
                "input_generation": fence,
                "user_generation": after.user_generation,
                "owned": before.owner == claim.lease_id,
                "generation": self.get_desktop_generation(workspace_id),
            }

    async def _input_status(self, workspace_id: uuid.UUID) -> DesktopState:
        """Report whether a user controls the input, and their takeover count."""
        lock = await self._desktop_lock(workspace_id)
        async with lock:
            state = await self.lease_store.input_state(str(workspace_id))
        return {
            "ok": True,
            "user_control": state.user_control,
            "user_generation": state.user_generation,
            "input_owner": state.owner,
        }

    @live_interaction
    async def desktop_action(
        self,
        workspace_id: uuid.UUID,
        action: str,
        args: JsonObject | None = None,
    ) -> DesktopState:
        """Manage desktop leases, input ownership, and recordings."""
        payload = args or {}
        if action in {"activate", "hold"} and payload.get("kind") == "agent":
            raise ValueError("Agent desktop leases are process ownership only")
        if action == "activate":
            raise ValueError("Desktop lease activation is only supported through hold")
        if action in _LEASE_ACTIONS:
            return await self._lease_action(workspace_id, action, payload)
        if action == "input_status":
            return await self._input_status(workspace_id)
        if action in {"input_acquire", "input_release"}:
            return await self._input_action(
                workspace_id, payload, acquire=action == "input_acquire"
            )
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
            await _clipboard_call(
                display.guest_clipboard(info.instance_id, "write", text),
                "Failed to write desktop clipboard",
            )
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
                return await _clipboard_call(
                    display.guest_clipboard(info.instance_id, "copy", shift=shift),
                    "Failed to copy desktop selection",
                )
            if not await self._is_desktop_session_live(workspace_id):
                raise RuntimeError("Desktop session is not active")
            if self.capture_fence is not None:
                self.capture_fence.check_current(workspace_id)

            command = build_guest_command(shift=shift)
            exit_code, output = await _clipboard_call(
                asyncio.wait_for(
                    self._exec_desktop_shell(workspace_id, command), timeout=3.0
                ),
                "Failed to copy desktop selection",
            )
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
            return await _clipboard_call(
                display.guest_clipboard(info.instance_id, "read"),
                "Failed to read desktop clipboard",
            )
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
