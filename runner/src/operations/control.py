"""How the runner that runs and the installer that replaces it work together."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from dataclasses import dataclass

import structlog

from src.services.control_files import ControlFiles, RunnerStatus

from .executor import OperationExecutor

logger = structlog.get_logger(__name__)

#: Seconds between two looks at the drain file.
_INTERVAL = 1.0
#: Seconds after which an unchanged status is written again.
_REPEAT = 10.0
#: Seconds for which the installer is kept waiting for a moment without any
#: operation once no image is built. A stop waits for them for a while, too.
_PATIENCE = 600.0


@dataclass(frozen=True)
class Reachability:
    """Whether the backend knows this process, and why not."""

    connected: bool
    error: str | None = None


class RunnerControl:
    """Tells the installer how the runner is and does what its drain file asks."""

    def __init__(
        self,
        files: ControlFiles,
        operations: OperationExecutor,
        *,
        version: str,
        reachability: Callable[[], Reachability],
    ) -> None:
        self._files = files
        self._operations = operations
        self._version = version
        self._reachability = reachability
        self._draining = False
        #: Since when no image has been built while an installer waits.
        self._quiet_since: float | None = None
        self._written: RunnerStatus | None = None
        self._written_at = 0.0

    async def run(self) -> None:
        """Keep status and drain file in step with the runner until cancelled."""
        while True:
            try:
                await self.step()
            except Exception:
                # A full disk, say. The installer notices the silence.
                logger.exception("runner_status_not_written")
            await asyncio.sleep(_INTERVAL)

    async def step(self) -> None:
        """Do what the drain file asks and write the status if it is due."""
        draining = await asyncio.to_thread(self._files.is_draining)
        await self._follow_drain(draining=draining)
        status, now = self._status(), time.monotonic()
        if status == self._written and now - self._written_at < _REPEAT:
            return
        await asyncio.to_thread(self._files.write_status, status)
        self._written, self._written_at = status, now

    async def _follow_drain(self, *, draining: bool) -> None:
        if draining == self._draining:
            return
        logger.info("runner_drain_changed", draining=draining)
        await self._operations.hold_images(hold=draining)
        self._draining = draining

    def _status(self) -> RunnerStatus:
        reachability = self._reachability()
        builds = self._operations.images_running
        return RunnerStatus(
            version=self._version,
            pid=os.getpid(),
            connected=reachability.connected,
            builds=builds,
            ready_to_stop=self._is_ready(builds),
            error=reachability.error,
        )

    def _is_ready(self, builds: int) -> bool:
        """Whether this is a good moment for the installer to stop the runner."""
        if not self._draining or builds:
            self._quiet_since = None
            return False
        now = time.monotonic()
        if self._quiet_since is None:
            self._quiet_since = now
        return (
            not self._operations.others_running or now - self._quiet_since > _PATIENCE
        )
