"""One execution worker's claims on the durable requests of the API processes."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Collection
from typing import TYPE_CHECKING

import structlog
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.harness.contracts.commands import (
    FAILED_CODE,
    INTERRUPTED_CODE,
    CommandFailed,
    CommandResult,
    failure,
)
from apps.harness.contracts.left_messages import is_left, pause_before_next
from apps.harness.execution.commands import HarnessCommandDispatcher, error_kind
from apps.harness.json_types import JsonObject
from apps.harness.models.commands import (
    ADMISSION_COMMAND_KINDS,
    COMMAND_POLL_SECONDS,
    CONTROL_COMMAND_KINDS,
    HarnessCommand,
)
from apps.harness.repositories.commands import QUEUED_SIGNAL, HarnessCommandRepository
from common.exceptions import ConflictError, NotFoundError, ServiceError
from common.task_stops import cancel_once, end_task
from common.wake_signals import Wake, wake_signals

if TYPE_CHECKING:
    from apps.harness.services import HarnessService

log = structlog.get_logger(__name__)

_CommandTask = asyncio.Task[None]


def _failure_result(exc: Exception) -> CommandFailed:
    """Describe a failed command; only service and value errors keep their text."""
    expected = isinstance(exc, (ServiceError, ValueError))
    result = failure(
        str(getattr(exc, "code", FAILED_CODE)),
        str(exc) if expected else "Execution request failed",
        kind=error_kind(exc),
    )
    if isinstance(exc, NotFoundError):
        result["error"]["resource"] = exc.resource
        result["error"]["identifier"] = exc.identifier
    return result


def _interrupted_result() -> CommandFailed:
    return failure(
        INTERRUPTED_CODE, "Execution request was interrupted before completion"
    )


class CommandLane:
    """Claim the requests of one worker and answer each exactly once.

    Requests are independently supervised so a stop or an answer can proceed
    while another request is awaiting workspace or provider preparation.
    """

    def __init__(
        self,
        service: HarnessService,
        owner_id: uuid.UUID,
        *,
        interval: float = COMMAND_POLL_SECONDS,
        max_admissions: int = 8,
        max_controls: int = 32,
    ) -> None:
        if max_admissions < 1 or max_controls < 1:
            raise ValueError("Execution command capacities must be positive")
        self.service = service
        self.owner_id = owner_id
        self.interval = interval
        self.max_admissions = max_admissions
        self.max_controls = max_controls
        self.repository = HarnessCommandRepository
        self.dispatcher = HarnessCommandDispatcher(service)
        self._poller: _CommandTask | None = None
        self._commands: dict[_CommandTask, HarnessCommand] = {}
        #: Set by a queued command and by one that ends: it frees capacity and
        #: releases the starts queued behind a stop.
        self._wake = Wake()
        #: Held from a claim until its request is among the commands.
        self._claiming = asyncio.Lock()
        #: Set when the worker is about to stop: no message is held back any more.
        self._ending = asyncio.Event()

    @property
    def busy(self) -> bool:
        """Whether a claimed request has no reply yet."""
        return bool(self._commands)

    def start(self) -> None:
        """Claim what this worker's state lets it claim, until stopped."""
        if self._poller is None:
            self._poller = asyncio.create_task(
                self._run(), name="harness-command-worker"
            )

    def look(self) -> None:
        """Read the queue now: this worker may claim more than before."""
        self._wake.set()

    async def finish_admissions(self) -> None:
        """Return once the starts claimed so far have begun their runs or failed.

        Nothing can hand over a run that is only being admitted.
        """
        await self._finish(ADMISSION_COMMAND_KINDS)

    async def finish_controls(self) -> None:
        """Claim nothing more; return once every other request has its answer.

        One that waited for a run on its way out goes back to the queue instead:
        it belongs to the run's next worker.
        """
        await self._end_claims()
        self._ending.set()
        await self._finish(CONTROL_COMMAND_KINDS)

    async def _finish(self, kinds: Collection[str]) -> None:
        async with self._claiming:
            pass  # A claim that has just committed is among the commands now.
        while claimed := [
            task for task, row in self._commands.items() if row.kind in kinds
        ]:
            await asyncio.wait(claimed)

    async def stop(self) -> None:
        """Claim nothing more and settle every claimed request."""
        await self._end_claims()
        await self.interrupt()

    async def _end_claims(self) -> None:
        poller, self._poller = self._poller, None
        if poller is not None:
            await end_task(poller)

    async def interrupt(self) -> None:
        """Cancel and join every request in progress."""
        await self._cancel_commands(tuple(self._commands.items()))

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
                    async with self._claiming:
                        allowed = self._allowed_kinds()
                        row = await self._claim(allowed) if allowed else None
                        if row is not None:
                            self._launch_command(row)
                            continue
                    await self._wake.wait(self.interval)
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
            cancel_once(task)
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
        payload: JsonObject = {}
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
            if isinstance(exc, (ConflictError, NotFoundError)) and await self._put_back(
                row
            ):
                return
            result = _failure_result(exc)
            # A steer that a run has fails only when this worker loses the run.
            undelivered = row.kind == "steer" and not isinstance(exc, ConflictError)
            if undelivered:
                result["error"]["undelivered"] = True
            if not isinstance(exc, (ServiceError, ValueError)):
                log.exception(
                    "harness_command_failed", command_id=str(row.id), secret_safe=True
                )
        if row.kind == "steer" and result["ok"] is False and is_left(payload):
            # What was accepted before the pause is not lost by a stop during it.
            with contextlib.suppress(asyncio.CancelledError, TimeoutError):
                age = timezone.now() - row.created_at
                async with asyncio.timeout(pause_before_next(age.total_seconds())):
                    await self._ending.wait()
        await self._complete(row, result)

    async def _put_back(self, row: HarnessCommand) -> bool:
        """Leave a refused control request to the worker that owns the run now.

        A run may move to another worker between the claim and the request's
        first effect. Refusals of an owner are its answer.
        """
        if row.kind not in CONTROL_COMMAND_KINDS:
            return False
        try:
            if await sync_to_async(self.repository.belongs_to)(row, self.owner_id):
                return False
            returned = await sync_to_async(self.repository.put_back)(
                row.id, self.owner_id
            )
        except Exception:
            log.exception(
                "harness_command_put_back_failed",
                command_id=str(row.id),
                secret_safe=True,
            )
            return False
        log.info("harness_command_put_back", command_id=str(row.id), kind=row.kind)
        return returned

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
                await sync_to_async(self.repository.settle)(row, result)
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
