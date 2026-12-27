"""Repairs what execution workers left behind that are gone.

Runs in the one worker that holds the scheduler's lease. It needs no user to
submit another prompt.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Collection
from typing import Protocol

import structlog
from asgiref.sync import sync_to_async

from apps.harness.access.runner_accessor import (
    RunnerWorkspaceAccessor,
    create_harness_accessor,
)
from apps.harness.engines.runs import HarnessRunService
from apps.harness.execution.membership import StaleObserver
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.commands import (
    HarnessCommandRepository,
    SteeringSnapshotRepository,
)
from apps.harness.repositories.execution_workers import ExecutionWorkerRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.recovery import RunRecoveryService
from apps.runners.services.composition import get_runner_service
from common.exceptions import NotFoundError
from common.wake_signals import Wake

log = structlog.get_logger(__name__)

#: How long the start waits for the first pass; an unreachable runner may
#: delay it, and nothing else has to wait for that.
FIRST_PASS_SECONDS = 10.0


class RecoveredRunPublisher(Protocol):
    """The live harness service that releases clients of a recovered run."""

    async def publish_recovered_run(
        self, session: HarnessSession, assistant: HarnessMessage
    ) -> None:
        """Reconcile local state and publish the recovered session."""
        ...


class DeadWorkers(Protocol):
    """Which workers are gone although nobody removed them (the membership)."""

    @property
    def dead(self) -> Collection[uuid.UUID]:
        """Return the workers that were silent for long enough."""
        ...

    @property
    def died(self) -> Wake:
        """Return what is set whenever another worker is found dead."""
        ...


class HarnessRecoveryWorker:
    """Settle the requests, runs and sessions of workers that are gone.

    A worker that ended took its row with it; one found dead loses its row here
    first. From then on nothing it owned counts as owned, and should it wake up
    it finds itself given up. A run is fenced before anything of it is touched,
    and an external run's runner lease is released before its turn ends.
    """

    def __init__(
        self,
        publisher: RecoveredRunPublisher,
        workers: DeadWorkers,
        *,
        interval: float = 30.0,
        overdue: StaleObserver | None = None,
    ) -> None:
        self.publisher = publisher
        self.workers = workers
        self.interval = interval
        self.runs = HarnessRunService()
        # A run its living worker lost track of. It is seen twice, so that an
        # outage nobody could renew runs in does not look like that.
        self._overdue = overdue or StaleObserver(max_gap=3 * interval)
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Repair what is known to be lost, then keep looking."""
        if self._task is not None:
            return
        self._overdue.reset()
        repaired = asyncio.Event()
        self._task = asyncio.create_task(
            self._run(repaired), name="harness-run-recovery"
        )
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(repaired.wait(), FIRST_PASS_SECONDS)

    async def stop(self) -> None:
        """End before another worker may repair."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self, repaired: asyncio.Event) -> None:
        sweep = True
        while True:
            try:
                await self.repair(sweep=sweep)
                sweep = False
            except Exception:
                log.exception("harness_recovery_iteration_failed", secret_safe=True)
            repaired.set()
            await self.workers.died.wait(self.interval)
            sweep = sweep or bool(self.workers.dead)

    async def repair(self, *, sweep: bool) -> None:
        """Give dead workers up and settle what nobody owns any more.

        *sweep* also settles sessions that are busy without any run. Requests
        settled long ago go for good.
        """
        if dead := tuple(self.workers.dead):
            await sync_to_async(ExecutionWorkerRepository.give_up)(dead)
        await sync_to_async(HarnessCommandRepository.interrupt_claimed)()
        abandoned = {row.id: row for row in await self.runs.list_ownerless()}
        abandoned.update(await self._forgotten())
        await self.runs.recover_all(
            # Those that need no runner first: one may be unreachable.
            sorted(abandoned.values(), key=lambda row: row.lease_id is not None),
            self._accessor,
            on_recovered=self._publish_recovered,
        )
        if sweep:
            await sync_to_async(RunRecoveryService().settle_unowned)()
        if sweep or abandoned:
            await sync_to_async(SteeringSnapshotRepository.clear_unowned)()
        await sync_to_async(HarnessCommandRepository.forget_completed)()

    async def _forgotten(self) -> dict[uuid.UUID, HarnessRun]:
        """Return the runs that stayed unrenewed while this process looked."""
        overdue = {row.id: row for row in await self.runs.list_overdue()}
        confirmed = self._overdue.observe(overdue.keys())
        return {run_id: row for run_id, row in overdue.items() if run_id in confirmed}

    async def _accessor(self, session_id: uuid.UUID) -> RunnerWorkspaceAccessor:
        session = await sync_to_async(HarnessSessionRepository.get_by_id)(session_id)
        if session is None:
            raise NotFoundError("HarnessSession", str(session_id))
        return await create_harness_accessor(
            get_runner_service(),
            str(session.workspace_id),
            default_timeout=15.0,
            allow_lease_cleanup=True,
        )

    async def _publish_recovered(self, run_id: uuid.UUID) -> None:
        """Release connected clients from their old busy/waiting presentation."""
        row = await sync_to_async(self.runs.repository.get_by_id)(run_id)
        if row is None:
            return
        await self.publisher.publish_recovered_run(row.session, row.assistant_message)
