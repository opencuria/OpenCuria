"""The single scheduled-work loop of the execution worker."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime

import structlog
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.harness.models.scheduled_messages import HarnessScheduledMessage
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from apps.scheduled_tasks.repositories.lease import ScheduledTaskLease
from apps.scheduled_tasks.services.launcher import ScheduledRunLauncher
from apps.scheduled_tasks.services.messages import ScheduledMessageDispatcher
from apps.scheduled_tasks.services.ports import RestartRecovery
from apps.scheduled_tasks.services.recovery import ScheduledTaskRecoveryService

log = structlog.get_logger(__name__)


class ScheduledTaskScheduler:
    """Single asyncio-loop scheduler started only by the execution worker."""

    def __init__(
        self,
        launcher: ScheduledRunLauncher | None = None,
        *,
        interval: float = 5.0,
        recovery: RestartRecovery | None = None,
        messages: ScheduledMessageDispatcher | None = None,
    ) -> None:
        self.launcher = launcher or ScheduledRunLauncher()
        self.recovery = recovery or ScheduledTaskRecoveryService(
            repository=self.launcher.repository
        )
        self.messages = messages or ScheduledMessageDispatcher(self.launcher)
        self.interval = interval
        self._task: asyncio.Task[None] | None = None
        self._lease_task: asyncio.Task[None] | None = None
        self._launch_tasks: set[asyncio.Task[object]] = set()
        self._lease = None
        self._started = False

    async def start(
        self, *, before_dispatch: Callable[[], Awaitable[None]] | None = None
    ) -> None:
        """Acquire process ownership before recovery and start one scheduler."""
        if self._started:
            return
        lease = ScheduledTaskLease()
        if not await lease.acquire():
            await lease.release()
            raise RuntimeError(
                "Another backend process owns the scheduled-task scheduler; "
                "run exactly one execution worker"
            )
        self._lease = lease
        try:
            await sync_to_async(self.recovery.recover_backend_restart)()
            await self.launcher.skip_due_on_startup()
            if before_dispatch is not None:
                await before_dispatch()
        except BaseException:
            try:
                await asyncio.shield(lease.release())
            finally:
                self._lease = None
            raise
        self._started = True
        self._lease_task = asyncio.create_task(
            self._renew_lease(), name="scheduled-task-lease-renewal"
        )
        self._task = asyncio.create_task(self._run(), name="scheduled-task-scheduler")

    async def stop(self) -> None:
        """Stop supervised work and release ownership even on teardown errors."""
        for task in (self._task, self._lease_task):
            if task is not None:
                task.cancel()
        try:
            pending = [task for task in (self._task, self._lease_task) if task]
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            for launch in self._launch_tasks:
                launch.cancel()
            if self._launch_tasks:
                await asyncio.gather(*self._launch_tasks, return_exceptions=True)
        finally:
            if self._lease is not None:
                await asyncio.shield(self._lease.release())
            self._lease = None
            self._task = None
            self._lease_task = None
            self._started = False

    async def _renew_lease(self) -> None:
        while True:
            await asyncio.sleep(15)
            try:
                held = self._lease is not None and await self._lease.renew()
            except Exception:
                log.exception("scheduled_task_lease_renewal_failed", secret_safe=True)
                held = False
            if not held:
                log.critical("scheduled_task_lease_lost")
                stopping = list(self._launch_tasks)
                if self._task is not None:
                    self._task.cancel()
                    stopping.append(self._task)
                for launch in stopping:
                    launch.cancel()
                if stopping:
                    await asyncio.gather(*stopping, return_exceptions=True)
                if self._lease is not None:
                    await asyncio.shield(self._lease.release())
                self._lease = None
                self._task = None
                self._lease_task = None
                self._started = False
                return

    def _supervise_launch(
        self,
        task: ScheduledTask,
        scheduled_for: datetime,
        ledger: ScheduledTaskRun,
    ) -> None:
        if len(self._launch_tasks) >= 10:
            launch = asyncio.create_task(
                sync_to_async(self.launcher.repository.update_run)(
                    ledger,
                    status=ScheduledTaskRun.Status.SKIPPED,
                    reason="scheduler_at_capacity",
                    finished_at=timezone.now(),
                    error="Too many scheduled launches are already in progress",
                ),
                name=f"scheduled-task-capacity-skip-{task.id}",
            )
            self._launch_tasks.add(launch)
            launch.add_done_callback(self._launch_tasks.discard)
            return
        launch = asyncio.create_task(
            self.launcher.dispatch_claimed(task, scheduled_for, ledger=ledger),
            name=f"scheduled-task-launch-{task.id}",
        )
        self._launch_tasks.add(launch)
        launch.add_done_callback(self._launch_tasks.discard)

    def _supervise_message(self, message: HarnessScheduledMessage) -> None:
        """Deliver a fenced chat message without blocking the scheduler loop."""
        launch = asyncio.create_task(
            self.messages.deliver(message),
            name=f"scheduled-message-delivery-{message.id}",
        )
        self._launch_tasks.add(launch)
        launch.add_done_callback(self._launch_tasks.discard)

    async def _run(self) -> None:
        while True:
            try:
                await self.launcher.reconcile_runs()
                await self.launcher.dispatch_due(on_claim=self._supervise_launch)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception(
                    "scheduled_task_scheduler_iteration_failed", secret_safe=True
                )
            try:
                await self.messages.dispatch_due(on_claim=self._supervise_message)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception(
                    "scheduled_message_scheduler_iteration_failed", secret_safe=True
                )
            await asyncio.sleep(self.interval)
