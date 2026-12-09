"""Terminal sessions: PTY start, input, resize, close and lease renewal."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import uuid
from typing import Any

import socketio
import structlog

from src.generated import realtime_runner as protocol
from src.realtime import json_object
from src.services.sessions.terminals import CLOSED, EXITED

from .connection import Connection

logger = structlog.get_logger(__name__)


def _terminal_lease(lease: object) -> tuple[str, uuid.UUID] | None:
    """Return one renewed ``(terminal_id, workspace_id)``; log invalid ones."""
    entry = json_object(lease)
    try:
        if entry is None:
            raise TypeError("terminal lease must be an object")
        return str(entry["terminal_id"]), uuid.UUID(entry["workspace_id"])
    except (KeyError, TypeError, ValueError):
        logger.warning("terminal_renew_invalid_lease")
        return None


class TerminalHandlers(Connection):
    """Bridge backend terminal events to the terminal manager."""

    async def _emit_terminal_closed(
        self, terminal_id: str, workspace_id: uuid.UUID | str | None, reason: str
    ) -> None:
        """Stop the PTY pump and tell the backend, which drops the route."""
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
        """Close unrenewed and idle terminals, also while disconnected."""
        while True:
            try:
                await self._service.terminal_manager.expire_terminals()
            except asyncio.CancelledError:
                return
            except Exception:
                logger.exception("terminal_sweep_failed")
            await asyncio.sleep(self._settings.terminal_sweep_interval)

    def _register_terminal_handlers(self) -> None:
        """Register terminal task and stream events."""
        self._on_unchecked(protocol.TASK_START_TERMINAL)(self._on_start_terminal)
        self._on_unchecked(protocol.TERMINAL_INPUT)(self._on_terminal_input)
        self._on_unchecked(protocol.TERMINAL_RESIZE)(self._on_terminal_resize)
        self._on_unchecked(protocol.TERMINAL_CLOSE)(self._on_terminal_close)
        self._on_unchecked(protocol.TERMINAL_RENEW)(self._on_terminal_renew)

    async def _on_start_terminal(self, data: dict[str, Any]) -> None:
        task_id = data.get("task_id", str(uuid.uuid4()))
        workspace_id = uuid.UUID(data["workspace_id"])
        log = logger.bind(task_id=task_id, workspace_id=str(workspace_id))
        log.info("task_received", task="start_terminal")
        try:
            terminal_id = await self._service.terminal_manager.start_terminal(
                workspace_id,
                cols=data.get("cols", 80),
                rows=data.get("rows", 24),
            )
            await self._emit(
                protocol.TERMINAL_STARTED,
                {
                    "task_id": task_id,
                    "workspace_id": str(workspace_id),
                    "terminal_id": terminal_id,
                },
            )
            reader_key = f"terminal:{terminal_id}"
            self._running_tasks[reader_key] = asyncio.create_task(
                self._pump_terminal(workspace_id, terminal_id, log)
            )
            log.info("terminal_started", terminal_id=terminal_id)
        except Exception as exc:
            await self._emit(
                protocol.WORKSPACE_ERROR,
                {"task_id": task_id, "error": str(exc)},
            )
            log.exception("start_terminal_failed")

    async def _pump_terminal(
        self,
        workspace_id: uuid.UUID,
        terminal_id: str,
        log: structlog.typing.FilteringBoundLogger,
    ) -> None:
        """Pump output until the PTY ends.

        Whoever closes the terminal first (shell exit, client, lease or idle
        expiry) notifies the backend once.
        """
        terminals = self._service.terminal_manager
        try:
            async for chunk in terminals.read_terminal(terminal_id):
                # Output during a backend outage is dropped; the lease
                # decides whether the terminal survives it.
                with contextlib.suppress(socketio.exceptions.SocketIOError):
                    await self._emit(
                        protocol.TERMINAL_OUTPUT,
                        {
                            "workspace_id": str(workspace_id),
                            "terminal_id": terminal_id,
                            "data": base64.b64encode(chunk).decode("ascii"),
                        },
                    )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("pty_read_failed")
        finally:
            try:
                await terminals.close_terminal(terminal_id, EXITED)
            except Exception:
                log.exception("terminal_cleanup_failed")
            reader_key = f"terminal:{terminal_id}"
            if self._running_tasks.get(reader_key) is asyncio.current_task():
                self._running_tasks.pop(reader_key, None)

    async def _open_terminal(self, data: dict[str, Any]) -> str | None:
        """Return the addressed terminal, or report it closed to the backend."""
        terminal_id = str(data.get("terminal_id") or "")
        workspace_id = str(data.get("workspace_id") or "")
        try:
            owned = self._service.terminal_manager.belongs_to(
                terminal_id, uuid.UUID(workspace_id)
            )
        except ValueError:
            owned = False
        if owned:
            return terminal_id
        await self._emit_terminal_closed(terminal_id, workspace_id, EXITED)
        return None

    async def _on_terminal_input(self, data: dict[str, Any]) -> None:
        terminal_id = await self._open_terminal(data)
        if terminal_id is None:
            return
        try:
            raw = base64.b64decode(data["data"])
            await self._service.terminal_manager.write_terminal(terminal_id, raw)
        except Exception:
            logger.exception("terminal_write_failed", terminal_id=terminal_id)

    async def _on_terminal_resize(self, data: dict[str, Any]) -> None:
        terminal_id = await self._open_terminal(data)
        if terminal_id is None:
            return
        try:
            await self._service.terminal_manager.resize_terminal(
                terminal_id, data.get("cols", 80), data.get("rows", 24)
            )
        except Exception:
            logger.exception("terminal_resize_failed", terminal_id=terminal_id)

    async def _on_terminal_close(self, data: dict[str, Any]) -> None:
        terminal_id = await self._open_terminal(data)
        if terminal_id is None:
            return
        try:
            await self._service.terminal_manager.close_terminal(terminal_id, CLOSED)
        except Exception:
            logger.exception("terminal_close_failed", terminal_id=terminal_id)

    async def _on_terminal_renew(self, data: dict[str, Any] | None) -> None:
        """Extend leases of attached terminals; report unknown ones closed."""
        leases = [
            lease
            for lease in map(_terminal_lease, (data or {}).get("terminals", []))
            if lease is not None
        ]
        unknown = self._service.terminal_manager.renew_terminals(leases)
        for terminal_id, workspace_id in unknown:
            await self._emit_terminal_closed(terminal_id, workspace_id, EXITED)
