"""The life of one execution worker: join, serve, drain, end.

Several workers live at once while a release is replaced. Each one follows its
state in the database: the active one admits runs and runs the scheduled work,
a draining one brings its own runs to an end and exits, one that stands by
waits for the active one to be dead.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

import structlog

from apps.harness.execution.command_lane import CommandLane
from apps.harness.models.commands import COMMAND_POLL_SECONDS, ExecutionWorkerState
from apps.runners.services.reply_routing import (
    start_runner_reply_relay,
    stop_runner_reply_relay,
)

if TYPE_CHECKING:
    from apps.harness.execution.handover import RunHandover
    from apps.harness.execution.membership import WorkerMembership
    from apps.harness.services import HarnessService

log = structlog.get_logger(__name__)


class BackgroundWorker(Protocol):
    """Lifecycle of a separately composed background-job collaborator."""

    async def start(self) -> None:
        """Start the job; return once it runs."""
        ...

    async def stop(self) -> None:
        """Stop the job and join its work."""
        ...


class DrainableWorker(BackgroundWorker, Protocol):
    """A background job whose work in progress may outlast its loop."""

    async def drain(self) -> None:
        """Begin nothing new; what is in progress goes on. ``start`` resumes."""
        ...

    @property
    def busy(self) -> bool:
        """Whether work is still in progress."""
        ...


class LaunchingWorker(DrainableWorker, Protocol):
    """A background job whose work in progress begins runs."""

    async def finish_launches(self) -> None:
        """Return once every launch in progress has begun its run or failed."""
        ...


@dataclass(frozen=True)
class SupervisedJobs:
    """The background lifecycles one execution process starts and stops."""

    #: Dispatches scheduled work and repairs what dead workers left behind, in
    #: the one worker that holds its lease.
    scheduler: LaunchingWorker
    notifications: BackgroundWorker
    #: Runs queued plugin setups in workspaces.
    plugin_setups: DrainableWorker


@dataclass(frozen=True)
class WorkerSettings:
    """Polling cadence, command capacities, time limits and transport hooks.

    Wake signals start the worker at once; ``interval`` is how often it looks
    for commands without one.
    """

    interval: float = COMMAND_POLL_SECONDS
    max_admissions: int = 8
    max_controls: int = 32
    #: How long the runs of a replaced worker may go on before they move.
    handover_after: float = 600.0
    #: How long runs get to move when the process is stopped,
    stop_handover_seconds: float = 45.0
    #: and how much of it the scheduled launches under way get to begin theirs.
    stop_launch_seconds: float = 10.0
    #: When a stop gives up on what does not end; below the 150 seconds after
    #: which Docker and systemd kill the process.
    stop_seconds: float = 120.0
    #: It gives up earlier once the database has been silent for so long.
    stop_cut_off_seconds: float = 10.0
    start_transport: Callable[[], Awaitable[None]] = start_runner_reply_relay
    stop_transport: Callable[[], Awaitable[None]] = stop_runner_reply_relay


class ExecutionWorker:
    """Own the runs of one process and follow its place among the workers."""

    def __init__(
        self,
        service: HarnessService,
        membership: WorkerMembership,
        jobs: SupervisedJobs,
        *,
        handover: RunHandover,
        settings: WorkerSettings | None = None,
    ) -> None:
        self.settings = settings or WorkerSettings()
        self.service = service
        self.membership = membership
        self.lane = CommandLane(
            service,
            membership.owner_id,
            interval=self.settings.interval,
            max_admissions=self.settings.max_admissions,
            max_controls=self.settings.max_controls,
        )
        self.scheduler = jobs.scheduler
        self.notifications = jobs.notifications
        self.plugin_setups = jobs.plugin_setups
        self.handover = handover
        service.run_service_for_engine().worker_id = membership.owner_id
        self._leading = False
        self._serving = False
        #: In how many seconds the runs were asked to leave; None: they stay.
        self._leaving_in: float | None = None
        self._supervisor: asyncio.Task[None] | None = None

    @property
    def owner_id(self) -> uuid.UUID:
        """The identity this worker owns runs and requests with."""
        return self.membership.owner_id

    async def start(self) -> None:
        """Prepare everything, then join the workers and follow the own state.

        Joining may replace the active worker, so it comes last: from then on
        this one serves.
        """
        if self._supervisor is not None:
            return
        try:
            await self.settings.start_transport()
            await self.membership.start()
        except BaseException:
            await self.settings.stop_transport()
            raise
        self._supervisor = asyncio.create_task(
            self._supervise(), name="harness-execution-worker"
        )

    async def wait_drained(self) -> None:
        """Return once the worker was replaced and owns nothing any more."""
        if self._supervisor is not None:
            await asyncio.shield(self._supervisor)

    async def stop(self) -> None:
        """End within ``stop_seconds``, whatever is in progress.

        What does not end in time is left to the next worker: this one then no
        longer counts as present, so its runs are recovered at once.
        """
        if self._supervisor is None:
            return
        self._supervisor.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._supervisor
        self._supervisor = None
        settling = asyncio.create_task(self._settle(), name="harness-execution-stop")
        if not await self._settled(settling):
            log.error("harness_execution_stop_timed_out", owner_id=str(self.owner_id))
        await self.membership.stop()
        await self.settings.stop_transport()

    async def _settled(self, settling: asyncio.Task[None]) -> bool:
        """Wait for the work of a stop; False when it is given up.

        Without the database nothing can be handed over or recorded, and what asks
        a runner waits for its time limit: the host or its Docker goes down, and
        every second of waiting only makes that last longer.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.settings.stop_seconds
        while (left := deadline - loop.time()) > 0:
            pause = min(left, self.settings.interval)
            if (await asyncio.wait({settling}, timeout=pause))[0]:
                return True
            silent = self.membership.seconds_without_database
            if silent > self.settings.stop_cut_off_seconds:
                return False
        return False

    async def _settle(self) -> None:
        """Take nothing new, let the runs move, then end what is still here."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.settings.stop_handover_seconds
        await self._end(self.handover.stop())
        self.handover.request(delay=0)
        await self._end(self._finish_launches())
        await self.membership.drain()
        jobs = asyncio.create_task(self._stop_jobs())
        moved = asyncio.create_task(self._end(self._let_runs_move()))
        await asyncio.wait({jobs, moved}, timeout=max(0.0, deadline - loop.time()))
        moved.cancel()
        await asyncio.wait({moved})
        # Also ends the starts that scheduled launches still wait for.
        await self._end(self.lane.stop())
        await jobs
        await self._end(self.service.shutdown_runs())

    async def _finish_launches(self) -> None:
        """Let the scheduled launches under way begin their runs, which then move.

        Their requests need a worker that still admits runs: maybe only this one.
        """
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(self.settings.stop_launch_seconds):
                await self.scheduler.drain()
                await self.scheduler.finish_launches()

    async def _let_runs_move(self) -> None:
        """Return once every run that can move has left or ended."""
        await self.lane.finish_admissions()
        await self.handover.join()
        await self.lane.finish_controls()

    async def _stop_jobs(self) -> None:
        await self._end(self.notifications.stop())
        await self._end(self.plugin_setups.stop())
        await self._end(self.scheduler.stop())

    @staticmethod
    async def _end(step: Awaitable[None]) -> None:
        """Carry out one step of a stop; its failure keeps no other from ending."""
        try:
            await step
        except Exception:
            log.exception("harness_execution_stop_step_failed", secret_safe=True)

    async def _supervise(self) -> None:
        """Follow the worker's state until it is drained."""
        while True:
            try:
                await self._follow()
                if await self._end_if_drained():
                    return
            except Exception:
                # The worker outlives every failure of one step and repeats it.
                log.exception("harness_execution_worker_step_failed", secret_safe=True)
            await self.membership.changed.wait(self.settings.interval)

    async def _follow(self) -> None:
        """Bring the jobs of this process in line with the worker's state."""
        membership = self.membership
        if membership.take_was_dead():
            await self._abandon()
        serving = membership.state != ExecutionWorkerState.STANDBY.value
        if serving and not self._serving:
            self.lane.start()
        elif self._serving and not serving:
            await self.lane.stop()
        self._serving = serving
        if membership.leads and not self._leading:
            await self._lead()
        elif self._leading and not membership.leads:
            await self._stop_leading()
        self._move_runs(serving=serving)

    def _move_runs(self, *, serving: bool) -> None:
        """Ask the runs to leave while another worker or a pause wants them to."""
        delay = None
        if serving and not self.membership.leads:
            delay = 0 if self.membership.paused else self.settings.handover_after
        if delay == self._leaving_in:
            return
        self._leaving_in = delay
        if delay is None:
            self.handover.withdraw()
        else:
            self.handover.request(delay=delay)

    async def _lead(self) -> None:
        await self.notifications.start()
        await self.handover.start()
        await self.plugin_setups.start()
        await self.scheduler.start()
        self._leading = True
        self.lane.look()

    async def _abandon(self) -> None:
        """End what another worker settled while this one counted as dead."""
        if self._leading:
            await self._stop_leading()
        await self.scheduler.stop()
        await self.lane.interrupt()

    async def _stop_leading(self) -> None:
        """Release what the next worker waits for."""
        await self.handover.stop()
        await self.scheduler.drain()
        await self.plugin_setups.drain()
        await self.notifications.stop()
        self._leading = False

    async def _end_if_drained(self) -> bool:
        """Leave the workers once a replaced one owns nothing any more."""
        if self.membership.state != ExecutionWorkerState.DRAINING.value:
            return False
        if (
            self.lane.busy
            or self.scheduler.busy
            or self.plugin_setups.busy
            or self.service.local_runs.busy
            or self.service.background.busy
        ):
            return False
        return await self.membership.leave_drained()
