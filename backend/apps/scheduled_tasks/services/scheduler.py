"""The single scheduled-work loop of the execution workers.

Every execution worker has a scheduler; the database lease lets exactly one of
them work. A worker that is replaced releases it at once and the next one, which
has been waiting for it, goes on.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import structlog
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.harness.models.scheduled_messages import HarnessScheduledMessage
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from apps.scheduled_tasks.repositories.lease import ScheduledTaskLease
from apps.scheduled_tasks.services.launcher import ScheduledRunLauncher
from apps.scheduled_tasks.services.messages import ScheduledMessageDispatcher
from apps.scheduled_tasks.services.ports import LostLaunchRecovery
from apps.scheduled_tasks.services.recovery import ScheduledTaskRecoveryService
from common.task_stops import end_task

log = structlog.get_logger(__name__)

#: Launches under way at once; further occurrences are skipped.
MAX_LAUNCHES = 10


@dataclass(frozen=True)
class SchedulerTiming:
    """How often the scheduler looks, in seconds."""

    #: For due work, while it holds the lease.
    dispatch: float = 5.0
    #: Whether the lease is free.
    lease_retry: float = 2.0
    #: Whether it still holds the lease.
    lease_renew: float = 15.0


class LeaseJob(Protocol):
    """Work that only the holder of the lease may do."""

    async def start(self) -> None:
        """Begin; return once dispatching may start."""
        ...

    async def stop(self) -> None:
        """End before the lease is released."""
        ...


class ScheduledTaskScheduler:
    """Dispatch scheduled work while this worker holds the lease."""

    def __init__(
        self,
        launcher: ScheduledRunLauncher | None = None,
        *,
        timing: SchedulerTiming | None = None,
        repair: LeaseJob | None = None,
        lost_launches: LostLaunchRecovery | None = None,
        messages: ScheduledMessageDispatcher | None = None,
    ) -> None:
        self.launcher = launcher or ScheduledRunLauncher()
        self.lost_launches = lost_launches or ScheduledTaskRecoveryService(
            repository=self.launcher.repository
        )
        self.messages = messages or ScheduledMessageDispatcher(self.launcher)
        self.timing = timing or SchedulerTiming()
        self.repair = repair
        self._task: asyncio.Task[None] | None = None
        self._launches: set[asyncio.Task[object]] = set()

    @property
    def busy(self) -> bool:
        """Whether launches of this worker are still under way."""
        return bool(self._launches)

    async def start(self) -> None:
        """Work as soon as the lease is free, and whenever it is held."""
        if self._task is None:
            self._task = asyncio.create_task(
                self._serve(), name="scheduled-task-scheduler"
            )

    async def drain(self) -> None:
        """Release the lease at once; launches under way go on."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.wait({task})

    async def finish_launches(self) -> None:
        """Return once every launch under way has begun its run or failed."""
        while self._launches:
            await asyncio.wait(tuple(self._launches))

    async def stop(self) -> None:
        """Release the lease and interrupt the launches under way."""
        await self.drain()
        launches = tuple(self._launches)
        for launch in launches:
            launch.cancel()
        await asyncio.gather(*launches, return_exceptions=True)

    async def _serve(self) -> None:
        """Wait for the lease, work while it is held, wait again once it is lost."""
        while True:
            try:
                await self._try_to_serve()
            except Exception:
                log.exception("scheduled_task_scheduler_failed", secret_safe=True)
            await asyncio.sleep(self.timing.lease_retry)

    async def _try_to_serve(self) -> None:
        lease = ScheduledTaskLease()
        held = await lease.acquire()  # Closes itself when it fails.
        try:
            if held:
                log.info("scheduled_task_lease_acquired")
                await self._work_while_held(lease)
        finally:
            await self._release(lease)

    @staticmethod
    async def _release(lease: ScheduledTaskLease) -> None:
        """Release the lease although the caller is being cancelled."""
        release = asyncio.create_task(lease.release())
        cancelled = False
        while not release.done():
            try:
                await asyncio.wait({release})
            except asyncio.CancelledError:
                cancelled = True
        if release.exception() is not None:
            # Its connection is gone, and the lease with it.
            log.warning("scheduled_task_lease_release_failed")
        if cancelled:
            raise asyncio.CancelledError

    async def _work_while_held(self, lease: ScheduledTaskLease) -> None:
        dispatching: asyncio.Task[None] | None = None
        try:
            if self.repair is not None:
                await self.repair.start()
            dispatching = asyncio.create_task(
                self._dispatch(), name="scheduled-task-dispatch"
            )
            while True:
                await asyncio.sleep(self.timing.lease_renew)
                if not await self._still_held(lease):
                    log.critical("scheduled_task_lease_lost")
                    return
        finally:
            try:
                if dispatching is not None:
                    await end_task(dispatching)
            finally:
                if self.repair is not None:
                    await self.repair.stop()

    @staticmethod
    async def _still_held(lease: ScheduledTaskLease) -> bool:
        try:
            return await lease.renew()
        except Exception:
            log.exception("scheduled_task_lease_renewal_failed", secret_safe=True)
            return False

    def _launch(self, work: Coroutine[object, object, object], name: str) -> None:
        launch = asyncio.create_task(work, name=name)
        self._launches.add(launch)
        launch.add_done_callback(self._launches.discard)

    def _launch_occurrence(
        self, task: ScheduledTask, scheduled_for: datetime, ledger: ScheduledTaskRun
    ) -> None:
        if len(self._launches) >= MAX_LAUNCHES:
            self._launch(
                sync_to_async(self.launcher.repository.update_run)(
                    ledger,
                    status=ScheduledTaskRun.Status.SKIPPED,
                    reason="scheduler_at_capacity",
                    finished_at=timezone.now(),
                    error="Too many scheduled launches are already in progress",
                ),
                f"scheduled-task-capacity-skip-{task.id}",
            )
            return
        self._launch(
            self.launcher.dispatch_claimed(task, scheduled_for, ledger=ledger),
            f"scheduled-task-launch-{task.id}",
        )

    def _launch_message(self, message: HarnessScheduledMessage) -> None:
        """Deliver a fenced chat message without blocking the scheduler loop."""
        self._launch(
            self.messages.deliver(message), f"scheduled-message-delivery-{message.id}"
        )

    async def _dispatch(self) -> None:
        while True:
            try:
                await sync_to_async(self.lost_launches.recover_lost_launches)()
                await self.launcher.reconcile_runs()
                await self.launcher.dispatch_due(on_claim=self._launch_occurrence)
            except Exception:
                log.exception(
                    "scheduled_task_scheduler_iteration_failed", secret_safe=True
                )
            try:
                await self.messages.dispatch_due(on_claim=self._launch_message)
            except Exception:
                log.exception(
                    "scheduled_message_scheduler_iteration_failed", secret_safe=True
                )
            await asyncio.sleep(self.timing.dispatch)
