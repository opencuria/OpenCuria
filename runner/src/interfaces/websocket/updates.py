"""What the runner says about itself: its version, abilities and last update."""

from __future__ import annotations

import asyncio

import structlog

from src.generated import realtime_runner as protocol

from .connection import Connection

logger = structlog.get_logger(__name__)

#: What the backend may rely on. It never looks at the version for that.
CAPABILITIES: tuple[str, ...] = (
    "streams.resume",
    "requests.replay",
    "terminals.attach",
)
_SELF_UPDATE = "runner.update"


def _refuse_update(_data: object, error: str) -> protocol.RunnerUpdateAck:
    return {"ok": False, "error": error}


class UpdateHandlers(Connection):
    """Report the runner's version and update, and answer the call for one."""

    def _register_update_handlers(self) -> None:
        """Register the call that updates the runner."""
        self._on_call(protocol.RUNNER_UPDATE, self._on_runner_update, _refuse_update)

    def _registration(self) -> protocol.RunnerRegister:
        """Return the first message of a connection."""
        capabilities = [*CAPABILITIES]
        if self._self_update.is_possible():
            capabilities.append(_SELF_UPDATE)
        return {
            "status": "ready",
            "inventory_epoch": self._inventory_epoch,
            "desktop_leases": {"epoch": self._desktop_epoch},
            "version": self._version,
            "capabilities": capabilities,
            "update": self._update,
        }

    async def _report_update(self) -> None:
        """Tell the backend how the update goes on, once per change.

        A new update is told even if it ended just like the last one: the backend
        waits for it. What a lost connection swallows is part of the next registration.
        """
        update = await asyncio.to_thread(self._self_update.state)
        if update != self._update or self._update_begun:
            self._update, self._update_begun = update, False
            if update is not None:
                await self._emit(protocol.RUNNER_UPDATE_STATUS, update)

    async def _on_runner_update(
        self, data: protocol.RunnerUpdate
    ) -> protocol.RunnerUpdateAck:
        refusal = self._self_update.start(data["version"])
        if refusal is None:
            self._update_begun = True
            return {"ok": True}
        logger.warning(
            "runner_update_refused", version=data["version"][:64], reason=refusal
        )
        return {"ok": False, "error": refusal}
