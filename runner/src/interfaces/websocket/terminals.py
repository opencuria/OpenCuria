"""Terminal sessions: start, attach, input, resize, close and lease renewal."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import uuid

import socketio
import structlog

from src.generated import realtime_runner as protocol
from src.realtime import json_object
from src.runtime.managed_process import ProcessOutput
from src.services.sessions.terminals.manager import CLOSED, EXITED
from src.services.sessions.terminals.session import TerminalGoneError

from .connection import Connection

logger = structlog.get_logger(__name__)


def _terminal_lease(lease: protocol.TerminalLease) -> tuple[str, uuid.UUID] | None:
    """Return one renewed ``(terminal_id, workspace_id)``; log invalid ones."""
    try:
        return lease["terminal_id"], uuid.UUID(lease["workspace_id"])
    except ValueError:
        logger.warning("terminal_renew_invalid_lease")
        return None


def _refuse_attach(_data: object, error: str) -> protocol.TerminalAttachAck:
    return {"ok": False, "error": error}


class TerminalHandlers(Connection):
    """Bridge backend terminal events to the terminal manager."""

    async def _emit_terminal_closed(
        self, terminal_id: str, workspace_id: uuid.UUID | str | None, reason: str
    ) -> None:
        """Stop relaying output and tell the backend, which drops the route."""
        reader = self._running_tasks.pop(f"terminal:{terminal_id}", None)
        if reader is not None and reader is not asyncio.current_task():
            reader.cancel()
        if not self._sio.connected:
            # Undelivered closes are reconciled by the next lease renewal.
            return
        await self._emit(
            protocol.TERMINAL_CLOSED,
            {
                "workspace_id": str(workspace_id or ""),
                "terminal_id": terminal_id,
                "reason": reason,
            },
        )

    async def _terminal_sweep_loop(self) -> None:
        """Close detached and idle terminals, also while disconnected."""
        while True:
            try:
                await self._service.terminal_manager.expire_terminals()
            except asyncio.CancelledError:
                return
            except Exception:
                logger.exception("terminal_sweep_failed")
            await asyncio.sleep(self._settings.terminal_sweep_interval)

    def _register_terminal_handlers(self) -> None:
        """Register the events of terminals and the call that attaches to one."""
        self._on(
            protocol.TASK_START_TERMINAL,
            self._on_start_terminal,
            self._refuse_start_terminal,
        )
        self._on_repeated_call(
            protocol.TERMINAL_ATTACH, self._on_terminal_attach, _refuse_attach
        )
        self._on(protocol.TERMINAL_INPUT, self._on_terminal_input)
        self._on(protocol.TERMINAL_RESIZE, self._on_terminal_resize)
        self._on(protocol.TERMINAL_CLOSE, self._on_terminal_close)
        self._on(protocol.TERMINAL_RENEW, self._on_terminal_renew)

    async def _refuse_start_terminal(self, data: object, error: str) -> None:
        """Answer an off-contract start the backend waits for with its task id."""
        task_id = (json_object(data) or {}).get("task_id")
        if isinstance(task_id, str):
            await self._emit(
                protocol.WORKSPACE_ERROR, {"task_id": task_id, "error": error}
            )

    async def _on_start_terminal(self, data: protocol.TerminalStart) -> None:
        """Open the terminal of a task, for which the backend asks until it knows.

        The terminal has the id of the task, so a copy finds the one that is open.
        """
        terminal_id = data["task_id"]
        if self._leaving or terminal_id in self._starting_terminals:
            return
        self._starting_terminals.add(terminal_id)
        start = asyncio.create_task(self._start_terminal(data))
        self._ending_requests.add(start)
        try:
            await start
        finally:
            self._ending_requests.discard(start)
            self._starting_terminals.discard(terminal_id)

    async def _start_terminal(self, data: protocol.TerminalStart) -> None:
        """Open a terminal unless it is open, and announce it before its output."""
        terminal_id = data["task_id"]
        workspace_id = uuid.UUID(data["workspace_id"])
        log = logger.bind(terminal_id=terminal_id, workspace_id=str(workspace_id))
        terminals = self._service.terminal_manager
        known = terminals.belongs_to(terminal_id, workspace_id)
        log.info("task_received", task="start_terminal", known=known)
        if not known:
            try:
                await terminals.start_terminal(
                    workspace_id,
                    terminal_id,
                    cols=data.get("cols", 80),
                    rows=data.get("rows", 24),
                    owner=data.get("owner"),
                )
            except Exception as exc:
                log.exception("start_terminal_failed")
                with contextlib.suppress(socketio.exceptions.SocketIOError):
                    await self._emit(
                        protocol.WORKSPACE_ERROR,
                        {"task_id": terminal_id, "error": str(exc)},
                    )
                return
        # The next copy of the start repeats what a lost connection swallows.
        with contextlib.suppress(socketio.exceptions.SocketIOError):
            await self._emit(
                protocol.TERMINAL_STARTED,
                {
                    "task_id": terminal_id,
                    "workspace_id": str(workspace_id),
                    "terminal_id": terminal_id,
                    "position": 0,
                },
            )
            if known:
                # Nobody was there for what it printed before.
                terminals.repeat_output(terminal_id)
        if not known:
            self._relay_terminal(workspace_id, terminal_id)

    async def _on_terminal_attach(
        self, data: protocol.TerminalAttach
    ) -> protocol.TerminalAttachAck:
        """Go on with the output from where the client has it."""
        try:
            position = await self._service.terminal_manager.attach_terminal(
                uuid.UUID(data["workspace_id"]),
                data["terminal_id"],
                data["owner"],
                data.get("position"),
            )
        except TerminalGoneError as gone:
            return {"ok": False, "code": "unknown", "error": str(gone)}
        except Exception as exc:
            logger.exception("terminal_attach_failed", terminal_id=data["terminal_id"])
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "position": position}

    async def _adopt_terminals(self) -> None:
        """Relay the terminals that the last process of the runner opened."""
        adopted = await self._service.terminal_manager.adopt_terminals()
        for terminal_id, workspace_id in adopted:
            self._relay_terminal(workspace_id, terminal_id)

    def _relay_terminal(self, workspace_id: uuid.UUID, terminal_id: str) -> None:
        """Send the output of a terminal in its own task."""
        self._running_tasks[f"terminal:{terminal_id}"] = asyncio.create_task(
            self._pump_terminal(workspace_id, terminal_id)
        )

    async def _pump_terminal(self, workspace_id: uuid.UUID, terminal_id: str) -> None:
        """Send output until the terminal has ended, and close it then.

        Whoever closes it first (shell exit, client, detached or idle expiry)
        notifies the backend once.
        """
        terminals = self._service.terminal_manager
        try:
            async for output in terminals.read_terminal(terminal_id):
                await self._send_output(workspace_id, terminal_id, output)
        except Exception:
            logger.exception("terminal_output_failed", terminal_id=terminal_id)
        await terminals.close_terminal(terminal_id, EXITED)

    async def _send_output(
        self, workspace_id: uuid.UUID, terminal_id: str, output: ProcessOutput
    ) -> None:
        # What a lost connection swallows is read again after the next one.
        with contextlib.suppress(socketio.exceptions.SocketIOError):
            await self._emit(
                protocol.TERMINAL_OUTPUT,
                {
                    "workspace_id": str(workspace_id),
                    "terminal_id": terminal_id,
                    "data": base64.b64encode(output.data).decode("ascii"),
                    "position": output.position,
                },
            )

    async def _open_terminal(self, terminal_id: str, workspace_id: str) -> str | None:
        """Return the addressed terminal, or report it closed to the backend."""
        try:
            owned = self._service.terminal_manager.belongs_to(
                terminal_id, uuid.UUID(workspace_id)
            )
        except ValueError:
            owned = False
        if owned:
            return terminal_id
        if self._leaving:
            # The terminals are the next process's already.
            return await self._leave_unanswered()
        await self._emit_terminal_closed(terminal_id, workspace_id, EXITED)
        return None

    async def _on_terminal_input(self, data: protocol.TerminalInput) -> None:
        """Type into a terminal; a failure leaves the backend without its ack."""
        terminal_id = await self._open_terminal(
            data["terminal_id"], data["workspace_id"]
        )
        if terminal_id is None:
            return
        try:
            raw = base64.b64decode(data["data"])
            await self._service.terminal_manager.write_terminal(terminal_id, raw)
        except Exception:
            logger.exception("terminal_write_failed", terminal_id=terminal_id)
            raise

    async def _on_terminal_resize(self, data: protocol.TerminalResize) -> None:
        terminal_id = await self._open_terminal(
            data["terminal_id"], data["workspace_id"]
        )
        if terminal_id is None:
            return
        try:
            await self._service.terminal_manager.resize_terminal(
                terminal_id, data["cols"], data["rows"]
            )
        except Exception:
            logger.exception("terminal_resize_failed", terminal_id=terminal_id)

    async def _on_terminal_close(self, data: protocol.TerminalClose) -> None:
        terminal_id = await self._open_terminal(
            data["terminal_id"], data["workspace_id"]
        )
        if terminal_id is None:
            return
        try:
            await self._service.terminal_manager.close_terminal(terminal_id, CLOSED)
        except Exception:
            logger.exception("terminal_close_failed", terminal_id=terminal_id)

    async def _on_terminal_renew(self, data: protocol.TerminalRenew) -> None:
        """Extend leases of attached terminals; report unknown ones closed."""
        leases = [
            lease
            for lease in map(_terminal_lease, data["terminals"])
            if lease is not None
        ]
        unknown = self._service.terminal_manager.renew_terminals(leases)
        if self._leaving:
            return
        for terminal_id, workspace_id in unknown:
            await self._emit_terminal_closed(terminal_id, workspace_id, EXITED)
