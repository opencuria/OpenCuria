"""Where a worker that is replaced gives its runs to the next one."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

import structlog
from asgiref.sync import sync_to_async

from apps.harness.repositories.run_handover import (
    RUN_READY_SIGNAL,
    RunHandoverRepository,
)
from common.wake_signals import Wake, wake_signals

if TYPE_CHECKING:
    from apps.harness.runs.handover import RunHandovers

log = structlog.get_logger(__name__)

#: How often the active worker looks for waiting runs without a signal.
ADOPTION_POLL_SECONDS = 2.0


class RunHandover(Protocol):
    """Moves the runs of a worker that drains, pauses or stops.

    The worker decides when its runs should leave and waits for the ones it
    still has; how a run pauses and continues elsewhere is this port's.
    """

    def request(self, *, delay: float) -> None:
        """Hand over the runs that wait for a user now, the others in *delay* seconds.

        Runs that reach no safe point keep running here. A later request
        replaces the earlier one.
        """
        ...

    def withdraw(self) -> None:
        """Keep the runs: the worker serves again."""
        ...

    async def join(self) -> None:
        """Return once no run is on its way out any more."""
        ...

    async def start(self) -> None:
        """Take over the runs that wait for this worker, from now on."""
        ...

    async def stop(self) -> None:
        """Take over no more runs; one that is being taken over is ours."""
        ...


class WorkerHandover:
    """Moves runs through the database: given away by one worker, adopted by another."""

    def __init__(
        self,
        runs: RunHandovers,
        worker_id: uuid.UUID,
        *,
        interval: float = ADOPTION_POLL_SECONDS,
    ) -> None:
        self._runs = runs
        self._worker_id = worker_id
        self._interval = interval
        self._adopter: asyncio.Task[None] | None = None
        self._marking: asyncio.Task[None] | None = None

    def request(self, *, delay: float) -> None:
        """Hand over the runs that wait for a user now, the others in *delay* seconds."""
        self._runs.request(delay=delay)
        self._mark(RunHandoverRepository.mark_requested)

    def withdraw(self) -> None:
        """Keep the runs that are not on their way out yet."""
        self._runs.withdraw()
        self._mark(RunHandoverRepository.mark_kept)

    async def join(self) -> None:
        """Return once every run that can move has left or ended."""
        await self._runs.join()

    async def start(self) -> None:
        """Adopt the waiting runs, from now on."""
        if self._adopter is None:
            self._adopter = asyncio.create_task(
                self._adopt(), name="harness-run-adoption"
            )

    async def stop(self) -> None:
        """Adopt no more runs; one that is being adopted goes on here."""
        adopter, self._adopter = self._adopter, None
        if adopter is not None:
            adopter.cancel()
            await asyncio.wait({adopter})

    async def _adopt(self) -> None:
        ready = Wake()
        with wake_signals().listen(RUN_READY_SIGNAL, ready):
            while True:
                try:
                    await self._runs.adopt_ready()
                except Exception:
                    # The database is away; the runs wait.
                    log.exception("harness_run_adoption_look_failed", secret_safe=True)
                await ready.wait(self._interval)

    def _mark(self, mark: Callable[[uuid.UUID], int]) -> None:
        """Note on the runs what was asked of them; nothing depends on it."""
        self._marking = asyncio.create_task(self._marked(mark, self._marking))

    async def _marked(
        self, mark: Callable[[uuid.UUID], int], earlier: asyncio.Task[None] | None
    ) -> None:
        if earlier is not None:
            await asyncio.wait({earlier})
        try:
            await sync_to_async(mark)(self._worker_id)
        except Exception:
            log.warning(
                "harness_run_handover_not_marked", exc_info=True, secret_safe=True
            )
