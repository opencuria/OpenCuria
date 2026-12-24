"""Independent execution lifetime for native agents and supervised background jobs."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

import structlog
from asgiref.sync import sync_to_async

from apps.harness.contracts.commands import CommandFailed, CommandResult, failure
from apps.harness.execution.commands import HarnessCommandDispatcher
from apps.harness.models.commands import (
    ADMISSION_COMMAND_KINDS,
    COMMAND_POLL_SECONDS,
    CONTROL_COMMAND_KINDS,
    EXECUTION_HEARTBEAT_SECONDS,
    HarnessCommand,
)
from apps.harness.repositories.commands import (
    QUEUED_SIGNAL,
    ExecutionHeartbeatRepository,
    HarnessCommandRepository,
    SteeringSnapshotRepository,
)
from apps.runners.services.reply_routing import (
    start_runner_reply_relay,
    stop_runner_reply_relay,
)
from common.exceptions import NotFoundError, ServiceError
from common.process_ownership import ExecutionProcessGuard, execution_process_lock_path
from common.realtime import get_sio_server
from common.wake_signals import Wake, wake_signals

if TYPE_CHECKING:
    from apps.harness.services import HarnessService

log = structlog.get_logger(__name__)

_CommandTask = asyncio.Task[None]


async def _start_transport() -> None:
    get_sio_server().manager.initialize()
    await start_runner_reply_relay()


class BackgroundWorker(Protocol):
    """Lifecycle of a separately composed background-job collaborator."""

    async def start(self) -> None:
        """Start the job; return once it runs."""
        ...

    async def stop(self) -> None:
        """Stop the job and join its work."""
        ...


class ExecutionScheduler(Protocol):
    """Scheduler startup must repair interrupted runs before dispatch."""

    async def start(self, *, before_dispatch: Callable[[], Awaitable[None]]) -> None:
        """Run *before_dispatch*, then begin dispatching scheduled work."""
        ...

    async def stop(self) -> None:
        """Stop dispatching and join scheduled work."""
        ...


class _IdleWorker:
    """A background job slot nothing fills."""

    async def start(self) -> None:
        """Do nothing."""

    async def stop(self) -> None:
        """Do nothing."""


@dataclass(frozen=True)
class SupervisedJobs:
    """The background lifecycles one execution process starts and stops."""

    scheduler: ExecutionScheduler
    notifications: BackgroundWorker
    recovery: BackgroundWorker
    #: Runs queued plugin setups in workspaces.
    plugin_setups: BackgroundWorker = field(default_factory=_IdleWorker)


@dataclass(frozen=True)
class WorkerSettings:
    """Polling cadence, command capacities and the runner transport hooks.

    Wake signals start the worker at once; ``interval`` is how often it looks
    for commands without one.
    """

    interval: float = COMMAND_POLL_SECONDS
    heartbeat_interval: float = EXECUTION_HEARTBEAT_SECONDS
    max_admissions: int = 8
    max_controls: int = 32
    start_transport: Callable[[], Awaitable[None]] = _start_transport
    stop_transport: Callable[[], Awaitable[None]] = stop_runner_reply_relay


def _failure_result(exc: Exception) -> CommandFailed:
    """Describe a failed command; only service and value errors keep their text."""
    expected = isinstance(exc, (ServiceError, ValueError))
    result = failure(
        str(getattr(exc, "code", "execution_failed")),
        str(exc) if expected else "Execution request failed",
        kind=type(exc).__name__,
    )
    if isinstance(exc, NotFoundError):
        result["error"]["resource"] = exc.resource
        result["error"]["identifier"] = exc.identifier
    return result


def _interrupted_result() -> CommandFailed:
    return failure(
        "execution_interrupted", "Execution request was interrupted before completion"
    )


class ExecutionWorker:
    """Own task memory and claim durable API commands under exclusive ownership."""

    def __init__(
        self,
        service: HarnessService,
        jobs: SupervisedJobs,
        *,
        guard: ExecutionProcessGuard | None = None,
        settings: WorkerSettings | None = None,
    ) -> None:
        settings = settings or WorkerSettings()
        if settings.max_admissions < 1 or settings.max_controls < 1:
            raise ValueError("Execution command capacities must be positive")
        self.max_admissions = settings.max_admissions
        self.max_controls = settings.max_controls
        self.service = service
        self.repository = HarnessCommandRepository
        self.heartbeats = ExecutionHeartbeatRepository
        self.heartbeat_interval = settings.heartbeat_interval
        self.guard = guard or ExecutionProcessGuard(execution_process_lock_path())
        self.scheduler = jobs.scheduler
        self.notifications = jobs.notifications
        self.recovery = jobs.recovery
        self.plugin_setups = jobs.plugin_setups
        self.owner_id = uuid.uuid4()
        self.dispatcher = HarnessCommandDispatcher(service)
        self.start_transport = settings.start_transport
        self.stop_transport = settings.stop_transport
        self.interval = settings.interval
        self._poller: _CommandTask | None = None
        self._heartbeat: _CommandTask | None = None
        self._commands: dict[_CommandTask, HarnessCommand] = {}
        #: Set by a queued command and by one that ends: it frees capacity and
        #: releases the starts queued behind a stop.
        self._wake = Wake()
        self._started = False

    async def start(self) -> None:
        """Acquire execution ownership and repair old effects before accepting work."""
        if self._started:
            return
        self.guard.acquire()
        try:
            await self.start_transport()
            await self.scheduler.start(before_dispatch=self._recover)
            await self.notifications.start()
            await self.plugin_setups.start()
            # Publish presence before claiming so API waiters see a live owner.
            await sync_to_async(self.heartbeats.beat)(self.owner_id)
            self._heartbeat = asyncio.create_task(
                self._beat(), name="harness-execution-heartbeat"
            )
            self._poller = asyncio.create_task(
                self._run(), name="harness-command-worker"
            )
            self._started = True
        except BaseException:
            await self.plugin_setups.stop()
            await self.notifications.stop()
            await self.recovery.stop()
            await self.scheduler.stop()
            await self.stop_transport()
            # Retain process ownership: startup may already have dispatched tasks.
            raise

    async def _recover(self) -> None:
        """Interrupt claimed commands: after a crash they must never be replayed."""
        await self.recovery.start()
        await sync_to_async(self.repository.interrupt_claimed)()
        await sync_to_async(SteeringSnapshotRepository.clear)()
        await sync_to_async(self.heartbeats.prune)()

    async def stop(self) -> None:
        """Stop admission and supervised jobs, then settle the worker's task trees."""
        if self._poller is not None:
            self._poller.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._poller
            self._poller = None
        await self.scheduler.stop()
        await self.plugin_setups.stop()
        await self.notifications.stop()
        await self.recovery.stop()
        # Commands are independently supervised so an abort/question can proceed
        # while another request is awaiting workspace or provider preparation.
        await self._cancel_commands(tuple(self._commands.items()))
        # Every claimed command has its reply now; queued ones fail fast instead
        # of waiting for this lifetime while native runs drain.
        await self._stop_heartbeat()
        await self.service.shutdown_runs()
        await self.stop_transport()
        self._started = False
        # Process exclusion deliberately lasts until exit, including cleanup.

    async def _beat(self) -> None:
        """Renew presence for as long as this lifetime accepts commands."""
        while True:
            await asyncio.sleep(self.heartbeat_interval)
            try:
                await sync_to_async(self.heartbeats.beat)(self.owner_id)
            except Exception:
                log.exception("harness_execution_heartbeat_failed", secret_safe=True)

    async def _stop_heartbeat(self) -> None:
        if self._heartbeat is None:
            return
        self._heartbeat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._heartbeat
        self._heartbeat = None
        try:
            await sync_to_async(self.heartbeats.remove)(self.owner_id)
        except Exception:
            # The presence expires on its own; shutdown must still settle runs.
            log.exception("harness_execution_heartbeat_remove_failed", secret_safe=True)

    def _allowed_kinds(self) -> set[str]:
        """Return the command kinds this worker still has capacity for."""
        admission_count = sum(
            row.kind in ADMISSION_COMMAND_KINDS for row in self._commands.values()
        )
        control_count = len(self._commands) - admission_count
        allowed: set[str] = set()
        if admission_count < self.max_admissions:
            allowed.update(ADMISSION_COMMAND_KINDS)
        if control_count < self.max_controls:
            allowed.update(CONTROL_COMMAND_KINDS)
        return allowed

    async def _claim(self, allowed: set[str]) -> HarnessCommand | None:
        """Claim one command; a claim in flight is never abandoned on shutdown."""
        claim = asyncio.create_task(
            sync_to_async(self.repository.claim)(self.owner_id, allowed_kinds=allowed)
        )
        try:
            return await asyncio.shield(claim)
        except asyncio.CancelledError:
            # A committing claim cannot be abandoned between storage and task
            # creation, even during graceful process shutdown.
            while not claim.done():
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.wait({claim})
            try:
                row = claim.result()
            except Exception:
                log.exception("harness_claim_failed_during_shutdown", secret_safe=True)
                raise asyncio.CancelledError from None
            if row is not None:
                self._launch_command(row)
            raise

    async def _run(self) -> None:
        with wake_signals().listen(QUEUED_SIGNAL, self._wake):
            while True:
                try:
                    allowed = self._allowed_kinds()
                    row = await self._claim(allowed) if allowed else None
                    if row is None:
                        await self._wake.wait(self.interval)
                        continue
                    self._launch_command(row)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("harness_command_poll_failed", secret_safe=True)
                    await asyncio.sleep(self.interval)

    def _launch_command(self, row: HarnessCommand) -> None:
        task = asyncio.create_task(self._execute(row), name=f"harness-command:{row.id}")
        self._commands[task] = row
        task.add_done_callback(self._command_ended)

    def _command_ended(self, task: _CommandTask) -> None:
        self._commands.pop(task)
        self._wake.set()

    async def _cancel_commands(
        self, commands: tuple[tuple[_CommandTask, HarnessCommand], ...]
    ) -> bool:
        """Join cancellation/rollback once, including tasks cancelled before entry."""
        for task, _ in commands:
            if not task.done() and not task.cancelling():
                task.cancel()
        if commands:
            joined = asyncio.gather(
                *(task for task, _ in commands), return_exceptions=True
            )
            # A control or shutdown waiter must not cancel an admission again
            # while that admission is rolling back or persisting its outcome.
            while not joined.done():
                try:
                    await asyncio.shield(joined)
                except asyncio.CancelledError:
                    continue
            for task, row in commands:
                if task.cancelled():
                    await self._complete(row, _interrupted_result())
        owner = asyncio.current_task()
        return owner is not None and bool(owner.cancelling())

    async def _settle_earlier_admissions(
        self, control: HarnessCommand, session_id: uuid.UUID
    ) -> None:
        """Close the claim-to-entry gap before a stop or deletion of *session_id*."""
        earlier = tuple(
            (task, row)
            for task, row in self._commands.items()
            if row.session_id == session_id
            and row.kind in ADMISSION_COMMAND_KINDS
            and (row.created_at, row.id.int) < (control.created_at, control.id.int)
        )
        if earlier:
            # Preserve explicit stop provenance even when the admission has
            # already created its assistant shell but has not returned its reply.
            await self.service.request_stop(session_id)
            if await self._cancel_commands(earlier):
                raise asyncio.CancelledError

    async def _execute(self, row: HarnessCommand) -> None:
        result: CommandResult
        try:
            if row.kind in {"abort", "delete"} and row.session_id is not None:
                await self._settle_earlier_admissions(row, row.session_id)
            payload = self.repository.decode_payload(row)
            result = {
                "ok": True,
                "value": await self.dispatcher.execute(row.kind, payload),
            }
        except asyncio.CancelledError:
            result = _interrupted_result()
        except Exception as exc:
            # Task boundary: every failure becomes the command's reply; errors
            # that are not service or value errors are logged with traceback.
            result = _failure_result(exc)
            if not isinstance(exc, (ServiceError, ValueError)):
                log.exception(
                    "harness_command_failed", command_id=str(row.id), secret_safe=True
                )
        await self._complete(row, result)

    async def _complete(self, row: HarnessCommand, result: CommandResult) -> None:
        """Retain the original outcome through cancellation of writes or backoff."""
        completion = asyncio.create_task(self._persist_result(row, result))
        # The worker owns this terminal outcome even if stop() cancels its
        # command waiter. Shield the whole retry lifetime, including sleeps.
        while not completion.done():
            try:
                await asyncio.shield(completion)
            except asyncio.CancelledError:
                continue
        completion.result()

    async def _persist_result(self, row: HarnessCommand, result: CommandResult) -> None:
        """Retry only persistence; effects and outcome selection run exactly once."""
        while True:
            try:
                await sync_to_async(self.repository.complete)(
                    row.id, self.owner_id, result
                )
            except Exception:
                # Persistence boundary: the outcome is fixed, keep retrying it.
                log.exception(
                    "harness_command_completion_failed",
                    command_id=str(row.id),
                    secret_safe=True,
                )
                await asyncio.sleep(self.interval)
            else:
                return
