"""Independent durable delivery loop shared by deployment and tests."""

import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Protocol, TypeVar

import structlog
from asgiref.sync import sync_to_async

from apps.credentials.services.credentials import CredentialSvc
from apps.licensing.services.admission import WindowsLicenseAdmission
from apps.runners.domain.lifecycle_values import realtime_status
from apps.runners.models.inventory import InventoryRefresh
from apps.runners.models.workspaces import LifecycleCommand
from apps.runners.repositories.deletion_progress import DeletionProgressRepository
from apps.runners.repositories.inventory import InventoryRepository
from apps.runners.repositories.lifecycle import ChildFenceNotice, OperationRepository
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.credential_sync import CredentialSyncService
from common.generated import realtime_frontend as frontend_events
from common.generated import realtime_runner as runner_events

from .capture import CaptureService
from .image_retention import ImageRetentionService
from .recreate import RecreateService
from .windows_activation import windows_activation_payload

#: Deliveries that boot a workspace and carry its Windows activation input.
BOOT_EVENTS = {
    runner_events.TASK_CREATE_WORKSPACE,
    runner_events.TASK_CREATE_WORKSPACE_FROM_IMAGE_INSTANCE,
    runner_events.TASK_RESUME_WORKSPACE,
}
#: Persisted lifecycle event names, resolved back to their catalogue events.
LIFECYCLE_EVENTS = {
    str(event): event
    for event in runner_events.BACKEND_TO_RUNNER_CALLS
    if event.startswith("task:")
}

logger = structlog.get_logger(__name__)

T = TypeVar("T")

#: Cadence of the stages no command waits for: retention locks every image
#: line, licenses of deleted workspaces are freed with them.
HOUSEKEEPING_SECONDS = 30.0


class RunnerEmitter(Protocol):
    """Emits events to runner rooms: the Socket.IO server or a queue manager."""

    async def emit(self, event: str, data: object, *, room: str | None = None) -> None:
        """Send one event to the room of a runner session."""
        ...


@dataclass
class _Stages:
    """Run independent recovery stages; a failing stage never starves the rest."""

    failures: list[tuple[str, Exception]] = field(
        default_factory=list[tuple[str, Exception]]
    )

    async def run(self, name: str, operation: Callable[[], T], fallback: T) -> T:
        """Run one stage in a worker thread; on failure log it and go on."""
        try:
            return await sync_to_async(operation)()
        except Exception as error:
            # A broken coordinator must not starve unrelated durable commands.
            # Still fail the tick after making progress so the supervisor
            # never treats a persistent database/coordinator fault as healthy.
            self.failures.append((name, error))
            logger.exception(
                "lifecycle_recovery_stage_failed", stage=name, secret_safe=True
            )
            return fallback

    def raise_failures(self) -> None:
        """Fail the tick if any stage failed."""
        if self.failures:
            names = ", ".join(name for name, _ in self.failures)
            raise RuntimeError(
                f"Lifecycle recovery stages failed: {names}"
            ) from self.failures[0][1]


async def _notify_finished(finished: list[ChildFenceNotice], stages: _Stages) -> None:
    """Tell the frontend which workflows finished, each independently."""
    frontend = RunnerService().frontend_bus
    for result in finished:
        try:
            workspace_id = result["workspace_id"]
            status = result.get("status")
            if status:
                await sync_to_async(frontend.forward_to_frontend)(
                    frontend_events.WORKSPACE_STATUS_CHANGED,
                    {"workspace_id": workspace_id, "status": realtime_status(status)},
                    workspace_id,
                )
            await sync_to_async(frontend.forward_workspace_operation)(
                workspace_id, None
            )
            if result["diagnostic"]:
                await sync_to_async(frontend.forward_to_frontend)(
                    frontend_events.WORKSPACE_ERROR,
                    {"workspace_id": workspace_id, "error": result["diagnostic"]},
                    workspace_id,
                )
        except Exception as error:
            stages.failures.append(("notification", error))
            logger.exception("lifecycle_recovery_notification_failed", secret_safe=True)


async def _request_inventories(
    transport: RunnerEmitter, refreshes: list[InventoryRefresh]
) -> None:
    """Ask runners for the full scans administrators requested."""
    for refresh in refreshes:
        try:
            await transport.emit(
                runner_events.INVENTORY_REFRESH, {}, room=refresh.runner.sid
            )
        except Exception:
            logger.exception(
                "inventory_refresh_deferred",
                runner_id=str(refresh.runner_id),
                secret_safe=True,
            )


async def _request_inspections(
    transport: RunnerEmitter, unresolved: list[LifecycleCommand]
) -> None:
    """Ask runners for evidence about unresolved lifecycle attempts."""
    for row in unresolved:
        try:
            await transport.emit(
                runner_events.OPERATION_INSPECT_REQUEST,
                OperationRepository.envelope(row, {}),
                room=row.task.runner.sid,
            )
        except Exception:
            logger.exception(
                "operation_inspection_deferred",
                task_id=str(row.task_id),
                secret_safe=True,
            )


async def _delivery_payload(command: LifecycleCommand) -> dict[str, object]:
    """Compose a command's payload with its credentials and activation input."""
    payload = await sync_to_async(OperationRepository.delivery_payload)(command)
    workspace = command.task.workspace if command.task.workspace_id else None
    if workspace is None:
        return payload
    if command.event in {*BOOT_EVENTS, runner_events.TASK_INJECT_CREDENTIALS}:
        resolved = await sync_to_async(CredentialSvc().resolve_workspace_credentials)(
            workspace
        )
        payload.update(CredentialSyncService.resolved_credentials_payload(resolved))
    if command.event in BOOT_EVENTS:
        payload.update(await sync_to_async(windows_activation_payload)(workspace))
    return payload


async def _fail_undeliverable(command: LifecycleCommand) -> None:
    """Fail a command whose stored event the runner catalogue does not name."""
    logger.error(
        "lifecycle_event_unknown",
        task_id=str(command.task_id),
        stored_event=command.event,
    )
    await sync_to_async(OperationRepository.fail_unissued)(
        command.task,
        f"Unknown runner operation {command.event!r}: it cannot be delivered. "
        "Retry the action.",
    )


async def _deliver_commands(
    transport: RunnerEmitter, commands: list[LifecycleCommand]
) -> None:
    """Deliver due durable commands, each independently."""
    for command in commands:
        try:
            event = LIFECYCLE_EVENTS.get(command.event)
            if event is None:
                # A renamed event or a row of another release: never
                # deliverable, so the task fails at once instead of retrying.
                await _fail_undeliverable(command)
                continue
            if not await sync_to_async(DeletionProgressRepository.delivery_allowed)(
                command.task_id
            ):
                continue
            data = OperationRepository.envelope(
                command, await _delivery_payload(command)
            )
            await transport.emit(event, data, room=command.task.runner.sid)
        except Exception:
            # Retain lease/backoff: transient credential/DB/transport failures
            # must not irreversibly fail an execution that has never started.
            logger.exception(
                "lifecycle_delivery_deferred",
                task_id=str(command.task_id),
                secret_safe=True,
            )


class RecoveryService:
    """One bad command must not stop delivery of other durable commands."""

    def __init__(self) -> None:
        # Monotonic time counts from the host's boot: the first tick is due.
        self._housekept_at = -math.inf

    async def tick(self, transport: RunnerEmitter) -> None:
        """Advance durable coordinators and deliver due commands independently."""
        stages = _Stages()
        await stages.run("deletion", DeletionProgressRepository.tick, None)
        finished = await stages.run("capture", CaptureService.tick, [])
        finished += await stages.run("recreate", RecreateService.tick, [])
        if finished:
            await _notify_finished(finished, stages)
        if time.monotonic() - self._housekept_at >= HOUSEKEEPING_SECONDS:
            await self._keep_house(stages)
        await _request_inventories(
            transport,
            await stages.run("inventory", InventoryRepository.refresh_candidates, []),
        )
        await _request_inspections(
            transport,
            await stages.run("inspection", OperationRepository.list_for_inspection, []),
        )
        commands = await stages.run(
            "commands",
            partial(
                OperationRepository.candidates,
                delivery_allowed=DeletionProgressRepository.delivery_allowed,
            ),
            [],
        )
        await _deliver_commands(transport, commands)
        stages.raise_failures()

    async def _keep_house(self, stages: _Stages) -> None:
        """Run the slow stages; after a failure they are due at the next tick."""
        failed = len(stages.failures)
        await stages.run("retention", ImageRetentionService.tick, [])
        await stages.run(
            "windows_licenses", WindowsLicenseAdmission().release_deleted, 0
        )
        if len(stages.failures) == failed:
            self._housekept_at = time.monotonic()
